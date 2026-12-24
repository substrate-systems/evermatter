//! A collection that its caller declares with a whole manifest (`record_memory` and `plan_memory` `create`,
//! `writer._prepare_create`).
//!
//! The text is stored as it was sent, with the id that the engine draws where it names none, and with what the Planning
//! scaffold adds, which Python renders. A header that two readers of YAML could take in two ways, a part of a manifest
//! that is more than rows and their pages, and a manifest that Python would refuse go back.

use std::collections::BTreeMap;

use rusqlite::{params, Connection, OptionalExtension};
use serde::Deserialize;
use serde_json::{Map, Value};

use super::founded::{folded, Facts, Founded, Founding, Page};
use super::{governance, is_reason, planned, stated, timeline, transition, Dates, Profile, Rules, WARNINGS};
use crate::derive::unicode::casefold;
use crate::fold::Unicode;
use crate::json::J;
use crate::note::{back, require};
use crate::protocol::Reason::{ArgsUnported, CollectionShape, Governance, NameUnresolved, RegistrySkew, StoreClosed};
use crate::read::{canonical_uuid, split_frontmatter};
use crate::records::{Kind, Spec, State};
use crate::save::plan::{Plan, Turn};
use crate::save::terminal::dashed;
use crate::save::{Refusal, Request};
use crate::yaml::{self, Mode, Y};

/// `structured_collections._MAX_MANIFEST_BYTES`, `_MAX_SCHEMA_FIELDS`, `_MAX_SCHEMA_DEPTH`, and the most bytes of a name,
/// choices of a field and fields of a natural key.
const MAX_MANIFEST_BYTES: usize = 512 * 1024;
const MAX_FIELDS: usize = 128;
const MAX_DEPTH: usize = 8;
const MAX_NAME_BYTES: usize = 128;
const MAX_CHOICES: usize = 64;
const MAX_KEY_FIELDS: usize = 16;
/// The keys of a manifest that name the collection.
const IDS: [&str; 2] = ["evermatter_id", "exomem_id"];
/// The keys that every manifest here has, and those that it may have. Python checks or carries on any other.
const NEEDED: [&str; 8] = [
    "type", "title", "semantic_profile", "collection_version", "schema_version", "lifecycle", "storage", "item_schema",
];
const ALLOWED: [&str; 8] = ["description", "tags", "projects", VIEW_MODE, DATED, SUBJECT, "follow_up", "item_presentation"];
const VIEW_MODE: &str = "view_mode";
const DATED: &str = "dated";
const SUBJECT: &str = "subject";
/// What the Planning scaffold may add beside the fields.
const VIEWS: &str = "views";
/// The keys of a field that say no more than what its values are.
const FIELD: [&str; 11] = [
    "type", "required", "enum", "items", "properties", "link_kind", "relation", "offset", "depends_on", "references", "description",
];
/// The parts of `subject` (`structured_collections.parse_subject`), and its bounds.
const SUBJECT_PARTS: [&str; 6] = ["field", "measure", "state", "order", "show", "recent"];
const MAX_SHOWN: usize = 4;
const MAX_RECENT: i64 = 10;

/// The arguments of `records.create` and `plans.create`.
#[derive(Deserialize)]
struct Call {
    manifest_path: String,
    manifest_text: String,
    why: String,
    scaffold: Option<bool>,
    automatic: Option<bool>,
    #[serde(flatten)]
    other: Map<String, Value>,
}

/// `state.declared` of the frame (`save_state_create.declared`): what Python says of this manifest, after every check of
/// its own that reads no store.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Said {
    profile: String,
    /// The folder that every collection of the profile is below, and the name of a manifest.
    folder: String,
    leaf: String,
    source: String,
    /// The key under which a manifest gets an id.
    id_key: String,
    /// The text with what the scaffold adds, and the page that shows it up to its stamp: the parts around the id where the
    /// caller names none.
    text: Option<Vec<String>>,
    view: Vec<String>,
    tail: String,
    pages: Vec<String>,
    /// The fields that every plan has.
    core: BTreeMap<String, Core>,
    /// The link fields that pass a sensitivity class on, each with its relation.
    heirs: Vec<(String, String)>,
    warnings: Vec<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Core {
    #[serde(rename = "type")]
    kind: Kind,
    required: bool,
}

/// A field whose values name rows of another collection.
struct Reference {
    path: String,
    collection: String,
    /// Which field of the row gives each field of the other natural key, and its type. Empty for a key of one field.
    key: Vec<(String, String, Kind)>,
}

struct Draft {
    founding: Founding,
    references: Vec<Reference>,
}

/// The plan of a create. `arguments` are those of the operation.
pub fn plan(request: &Request, store: &Connection, arguments: &Value, profile: Profile) -> Result<Plan, Refusal> {
    let call: Call = serde_json::from_value(arguments.clone()).map_err(|_| back(ArgsUnported))?;
    require(call.other.values().all(Value::is_null) && is_reason(&call.why), ArgsUnported)?;
    let is_automatic = call.automatic == Some(true);
    require(!is_automatic || profile == Profile::Records, ArgsUnported)?;
    State::released(&request.state, &request.digests)?;
    let rules: Rules = stated(request, "record")?;
    request.agrees(rules.trail.leaves(store)?, "a registry or a manifest that the state was read from changed since")?;
    // Under a policy, Python rules on the manifest and on its place, also for the owner.
    let records = request.state.get("records");
    require(records.and_then(|records| records.get("policy_empty")) == Some(&Value::Bool(true)), Governance)?;
    // A path or a page that is retired may hide what is there from the caller.
    let retired = records.and_then(|records| records.get("tombstones"));
    require(retired.and_then(Value::as_array).is_some_and(Vec::is_empty), NameUnresolved)?;
    let (Ok(Some(facts)), Ok(Some(said))) =
        (stated::<Option<Facts>>(request, "create"), stated::<Option<Said>>(request, "declared"))
    else {
        // Without a word on this manifest, only Python can make its collection. Without one at all, none is made here.
        let is_told = matches!(stated::<Option<Facts>>(request, "create"), Ok(Some(_)))
            && matches!(stated::<Option<Said>>(request, "declared"), Ok(None));
        return Err(back(if is_told { ArgsUnported } else { StoreClosed }));
    };
    let draft = Draft::of(request, call, facts, said, rules, profile)?;
    draft.is_free(store)?;
    if is_automatic {
        require(draft.founding.facts.is_silent, ArgsUnported)?;
        draft.founding.has_room(store, request.given.at_ns)?;
    }
    Ok(draft.plan(request))
}

impl Draft {
    fn of(
        request: &Request, call: Call, facts: Facts, said: Said, rules: Rules, profile: Profile,
    ) -> Result<Draft, Refusal> {
        let unicode = Unicode::named(&rules.unicode).ok_or_else(|| back(RegistrySkew))?;
        require(said.profile == profile.name() && facts.of.name == profile.name(), CollectionShape)?;
        let mut ids = request.given.ids();
        let (asked, id) = named(&call.manifest_text, &said.id_key, || dashed(ids.take()?))?;
        let (transition, basis) = (transition(ids.take()?), dashed(ids.take()?)?);
        let mut token = None;
        while let Ok(id) = ids.take() {
            token = Some(id.to_owned());
        }
        let token = token.ok_or(Refusal::NoIds)?;

        let folder = folder(&call.manifest_path, &said, unicode)?;
        let header = header(&asked)?;
        let source = checked(&header, profile, &folder, &said)?;
        // Python leaves the place of an id that it does not know.
        let is_cut = |parts: &Vec<String>| (parts.len() > 1) == (asked != call.manifest_text);
        require(is_cut(&said.view) && said.text.as_ref().is_none_or(is_cut), CollectionShape)?;
        let text = match &said.text {
            Some(parts) if profile == Profile::Planning && call.scaffold != Some(false) => {
                let text = parts.join(&id);
                is_kept(&header, &self::header(&text)?, &said)?;
                text
            }
            None => asked.clone(),
            Some(_) => return Err(back(CollectionShape)),
        };
        let header = self::header(&text)?;
        let schema = Schema::read(&header, &rules, profile, &said)?;
        let specs = &schema.specs;
        let control = request.control();
        let is_dated = Dates::declared(&text, &control, specs, profile)?.is_some();
        subject(at(&header, SUBJECT), &schema, profile)?;
        let is_automatic = call.automatic == Some(true);
        require(!is_automatic || schema.size <= facts.bounds.fields, ArgsUnported)?;

        let mut found: Vec<(String, String)> = schema
            .references.iter().map(|reference| (reference.path.clone(), reference.collection.clone()))
            .chain(schema.links.iter().map(|(name, _)| (name.clone(), String::new()))).collect();
        found.sort_unstable();
        let is_link = |(name, relation): &(String, String)| schema.links.iter().any(|link| link.0 == *name && link.1.as_ref() == Some(relation));
        require(said.heirs.iter().all(is_link) && said.heirs.is_sorted(), CollectionShape)?;
        let is_below = |page: &String| page.strip_prefix(&source).is_some_and(|rest| rest.starts_with('/'));
        require(!said.pages.is_empty() && said.pages.iter().all(is_below), CollectionShape)?;

        let scaffold = call.scaffold != Some(false);
        let mut arguments = vec![
            ("manifest_text", J::str(&asked)), ("why", J::str(&call.why)), ("scaffold", J::Bool(scaffold)),
        ];
        if is_automatic {
            arguments.push(("automatic", J::Bool(true)));
        }
        Ok(Draft {
            founding: Founding {
                vault: rules.vault,
                profile,
                pages: said.pages,
                schema: at(&header, "item_schema").map(Y::to_json).unwrap_or(J::Null).canonical(),
                governance: governance(&header, unicode)?,
                page: Page { head: said.view.join(&id), tail: said.tail },
                references: found,
                heirs: said.heirs,
                is_dated,
                is_scaffolded: scaffold,
                is_automatic,
                warnings: said.warnings,
                arguments: J::obj(arguments),
                why: call.why,
                request_id: request.given.request_id.clone(),
                actor: request.given.audience.clone(),
                fields: schema.specs.iter().map(|(name, spec)| (name.clone(), spec.kind)).collect(),
                natural_key: schema.natural_key,
                manifest: call.manifest_path,
                facts, id, folder, source, text, transition, basis, token,
            },
            references: schema.references,
        })
    }

    /// Whether nothing stands against the collection, in the store or in the vault.
    fn is_free(&self, conn: &Connection) -> Result<(), Refusal> {
        let founding = &self.founding;
        let known = "SELECT EXISTS(SELECT 1 FROM collections WHERE collection_id=?)";
        let is_known: bool = conn.query_row(known, [&founding.id], |row| row.get(0))?;
        require(!is_known, ArgsUnported)?;
        founding.is_free(conn)?;
        // The place of its rows is no place for another collection.
        let mut held = conn.prepare("SELECT source_path FROM collections")?;
        let held = held.query_map([], |row| row.get(0))?.collect::<rusqlite::Result<Vec<String>>>()?;
        let ours = format!("{}/", folded(&founding.folder));
        if held.iter().any(|source| ours.starts_with(&format!("{}/", folded(source)))) {
            return Err(Refusal::PathHeld);
        }
        self.references.iter().try_for_each(|reference| reference.is_sound(conn, &founding.id))
    }

    fn plan(self, request: &Request) -> Plan {
        let (manifest, id) = (self.founding.manifest.clone(), J::str(&self.founding.id));
        let mut plan = planned(request, "create", &manifest, false, Box::new(move |tx, turn| self.commit(tx, turn)));
        super::create::made(&mut plan, id);
        plan
    }

    /// Store the collection and the intent, and give the answer of the call (`admission.create_new`).
    fn commit(self, tx: &Connection, turn: &Turn) -> Result<J, Refusal> {
        let founding = &self.founding;
        self.is_free(tx).map_err(|_| Refusal::Conflict)?;
        if founding.is_automatic {
            founding.has_room(tx, turn.at_ns).map_err(|_| Refusal::Conflict)?;
        }
        let founded = founding.store(tx, &timeline::written(turn.at_ns))?;
        founding.keep_history(tx)?;
        founding.leave(tx, &founded)?;
        let Founded { txn, receipt, seq, head, .. } = founded;
        let mut reply = vec![
            // The marker names the collection once Python has published it. It takes these words back where it did not.
            ("status", J::str("marker_admitted")),
            ("collection_id", J::str(&founding.id)),
            ("txn_id", J::Int(txn)),
            ("receipt", J::from_canonical(&receipt.canonical()).unwrap_or(receipt)),
            ("head", super::object(vec![("commit_seq", J::Int(seq)), ("head_hash", J::Str(head))])),
        ];
        if !founding.warnings.is_empty() {
            reply.push((WARNINGS, J::Arr(founding.warnings.iter().map(J::str).collect())));
        }
        Ok(super::object(reply))
    }
}

/// The folder of the manifest at `path`, where the path has the one spelling that the vault keeps.
fn folder(path: &str, said: &Said, unicode: Unicode) -> Result<String, Refusal> {
    let is_part = |part: &str| {
        !part.is_empty() && !part.starts_with('.') && part.trim() == part && !part.ends_with('.')
            && !part.contains(|letter: char| letter.is_control() || letter == '\\')
    };
    let is_spelled = unicode.nfc(path).as_deref() == Some(path) && !path.contains(|letter| unicode.predates(letter));
    require(is_spelled && path.split('/').all(is_part), ArgsUnported)?;
    let folder = path.strip_suffix(&said.leaf).and_then(|folder| folder.strip_suffix('/'));
    let is_below = |folder: &&str| folder.strip_prefix(&said.folder).is_some_and(|rest| rest.starts_with('/'));
    folder.filter(is_below).map(str::to_owned).ok_or_else(|| back(ArgsUnported))
}

/// The entries of the header. The subset of YAML is the one that both readers of Python take alike.
fn header(text: &str) -> Result<Vec<(String, Y)>, Refusal> {
    require(text.len() <= MAX_MANIFEST_BYTES && !text.contains(['\r', '\0', '\u{feff}']), CollectionShape)?;
    let (header, _) = split_frontmatter(text).ok_or_else(|| back(CollectionShape))?;
    match yaml::parse(header, Mode::Frontmatter) {
        Ok(Y::Map(entries)) => Ok(entries),
        _ => Err(back(CollectionShape)),
    }
}

fn at<'a>(entries: &'a [(String, Y)], name: &str) -> Option<&'a Y> {
    entries.iter().find(|(key, _)| key == name).map(|(_, value)| value)
}

fn text_at<'a>(entries: &'a [(String, Y)], name: &str) -> Option<&'a str> {
    if let Some(Y::Str(text)) = at(entries, name) { Some(text) } else { None }
}

/// The text with its id, and the id: the one that it names, or the one drawn for it (`memory_refs.add_id_to_markdown`).
fn named(text: &str, key: &str, draw: impl FnOnce() -> Result<String, Refusal>) -> Result<(String, String), Refusal> {
    let entries = header(text)?;
    let held: Vec<&Y> = entries.iter().filter(|(name, _)| IDS.contains(&name.as_str())).map(|(_, value)| value).collect();
    match held.as_slice() {
        [] => {
            let (header, _) = split_frontmatter(text).ok_or_else(|| back(CollectionShape))?;
            let end = "---\n".len() + header.len();
            let drawn = draw()?;
            Ok((format!("{}\n{key}: {drawn}{}", &text[..end], &text[end..]), drawn))
        }
        [Y::Str(id)] if canonical_uuid(id) => Ok((text.to_owned(), id.clone())),
        _ => Err(back(ArgsUnported)),
    }
}

/// Check the header beside its fields, and give the place of the rows.
fn checked(header: &[(String, Y)], profile: Profile, folder: &str, said: &Said) -> Result<String, Refusal> {
    let is_known = |name: &str| NEEDED.contains(&name) || ALLOWED.contains(&name) || IDS.contains(&name);
    let is_said = |name: &str, wanted: &str| text_at(header, name) == Some(wanted);
    let is_text = |name: &str| text_at(header, name).is_some_and(|text| !text.trim().is_empty());
    let is_sound = header.iter().all(|(name, _)| is_known(name))
        && is_said("type", "collection") && is_said("semantic_profile", profile.name())
        // A collection whose rows are in the store has a summary where its manifest names no mode.
        && (at(header, VIEW_MODE).is_none() || is_said(VIEW_MODE, "summary"))
        && is_text("title") && is_text("lifecycle")
        && matches!(at(header, "description"), None | Some(Y::Null | Y::Str(_)))
        && at(header, "collection_version") == Some(&Y::Int(1))
        && matches!(at(header, "schema_version"), Some(Y::Int(1..)));
    require(is_sound, CollectionShape)?;
    let Some(Y::Map(storage)) = at(header, "storage") else { return Err(back(CollectionShape)) };
    let is_store = storage.len() == 3 && text_at(storage, "strategy") == Some("sqlite")
        && at(storage, "format_version") == Some(&Y::Int(1));
    let source = text_at(storage, "source").filter(|_| is_store).ok_or_else(|| back(CollectionShape))?;
    // Python reads a place from the folder of the manifest, or from the vault.
    let is_same = said.source == source || said.source == format!("{folder}/{source}");
    let is_part = |part: &str| !part.is_empty() && !part.starts_with('.');
    let below = said.source.strip_prefix(folder).and_then(|rest| rest.strip_prefix('/'));
    require(is_same && below.is_some_and(|below| below.split('/').all(is_part) && below != said.leaf), CollectionShape)?;
    Ok(said.source.clone())
}

/// Whether the scaffold left all that the caller wrote: it adds core fields and views, and nothing else.
fn is_kept(asked: &[(String, Y)], made: &[(String, Y)], said: &Said) -> Result<(), Refusal> {
    let part = |entries: &[(String, Y)], name: &str| at(entries, "item_schema").and_then(|schema| schema.get(name)).cloned();
    let (Some(Y::Map(own)), Some(Y::Map(all))) = (part(asked, "fields"), part(made, "fields")) else {
        return Err(back(CollectionShape));
    };
    let is_added = |(name, _): &(String, Y)| said.core.contains_key(name);
    let is_whole = asked.iter().all(|(name, value)| name == "item_schema" || at(made, name) == Some(value))
        && made.iter().all(|(name, _)| name == VIEWS || at(asked, name).is_some())
        && part(asked, "natural_key") == part(made, "natural_key")
        && all.get(..own.len()) == Some(own.as_slice()) && all[own.len()..].iter().all(is_added);
    require(is_whole && at(asked, VIEWS).is_none(), CollectionShape)
}

/// `governance.manifest_metadata` of a manifest that names no classes.
fn governance(header: &[(String, Y)], unicode: Unicode) -> Result<String, Refusal> {
    let listed = |name: &str| match at(header, name) {
        None | Some(Y::Null) => Ok(Vec::new()),
        Some(Y::Seq(items)) => governance::lowered(unicode, &items.iter().map(Y::to_json).collect::<Vec<_>>()),
        Some(_) => Err(back(ArgsUnported)),
    };
    // A date in the list would read as its text.
    let is_text = |name: &str| match at(header, name) {
        Some(Y::Seq(items)) => items.iter().all(|item| matches!(item, Y::Str(_))),
        _ => true,
    };
    require(is_text("tags") && is_text("projects"), ArgsUnported)?;
    let projects = listed("projects")?;
    require(projects.iter().all(|name| !name.is_empty() && name.trim() == name), ArgsUnported)?;
    let list = |texts: Vec<String>| J::Arr(texts.into_iter().map(J::Str).collect());
    Ok(J::obj([("classes", J::Arr(Vec::new())), ("projects", list(projects)), ("tags", list(listed("tags")?))]).canonical())
}

/// `item_schema`, with its fields in the order of the text.
struct Schema {
    specs: Vec<(String, Spec)>,
    natural_key: Vec<String>,
    /// The fields that hold links, each with its relation.
    links: Vec<(String, Option<String>)>,
    references: Vec<Reference>,
    /// How many fields count for the bound of a collection that nobody asked for (`automatic_collection.field_count`).
    size: usize,
}

impl Schema {
    fn read(header: &[(String, Y)], rules: &Rules, profile: Profile, said: &Said) -> Result<Schema, Refusal> {
        let Some(Y::Map(schema)) = at(header, "item_schema") else { return Err(back(CollectionShape)) };
        let (Some(Y::Map(fields)), Some(Y::Seq(key))) = (at(schema, "fields"), at(schema, "natural_key")) else {
            return Err(back(CollectionShape));
        };
        require(schema.len() == 2 && (1..=MAX_FIELDS).contains(&fields.len()), CollectionShape)?;
        let mut specs: Vec<(String, Spec)> = Vec::with_capacity(fields.len());
        for (name, field) in fields {
            require(is_name(name) && !rules.excluded.contains(&casefold(name)), CollectionShape)?;
            is_field(field, 0, fields)?;
            let spec = serde_json::from_str(&field.to_json().canonical()).map_err(|_| back(CollectionShape))?;
            specs.push((name.clone(), spec));
        }
        let kind_of = |name: &str| specs.iter().find(|(field, _)| field == name).map(|(_, spec)| spec.kind);
        let natural_key = key.iter().map(|name| match name {
            Y::Str(name) if kind_of(name).is_some() => Some(name.clone()),
            _ => None,
        });
        let natural_key = natural_key.collect::<Option<Vec<_>>>().ok_or_else(|| back(CollectionShape))?;
        require((1..=MAX_KEY_FIELDS).contains(&natural_key.len()), CollectionShape)?;
        let is_first = |(at, name): (usize, &String)| !natural_key[..at].contains(name);
        require(natural_key.iter().enumerate().all(is_first), CollectionShape)?;
        if profile == Profile::Planning {
            let has = |(name, core): (&String, &Core)| {
                let field = specs.iter().find(|(field, _)| field == name);
                field.is_some_and(|(_, spec)| spec.kind == core.kind && (spec.required || !core.required))
            };
            require(said.core.iter().all(has), CollectionShape)?;
        }
        let mut references = Vec::new();
        for (name, field) in fields {
            references.extend(refers(name, field, &kind_of)?);
        }
        let links = fields.iter().filter_map(|(name, field)| {
            let mut link = field;
            while let ("array", Some(items)) = (type_of(link), link.get("items")) {
                link = items;
            }
            let relation = if let Some(Y::Str(relation)) = link.get("relation") { Some(relation.clone()) } else { None };
            (type_of(link) == "link").then(|| (name.clone(), relation))
        });
        let counted = fields.iter().filter(|(_, field)| !matches!(field.get("references"), Some(Y::Map(_))));
        Ok(Schema {
            links: links.collect(), references, natural_key,
            size: counted.map(|(_, field)| 1 + nested(field)).sum(),
            specs,
        })
    }
}

fn is_name(name: &str) -> bool {
    !name.is_empty() && name.len() <= MAX_NAME_BYTES
}

fn type_of(field: &Y) -> &str {
    if let Some(Y::Str(kind)) = field.get("type") { kind } else { "" }
}

/// The fields inside a field. One that refers to a row does not count.
fn nested(field: &Y) -> usize {
    let inside = if let Some(Y::Map(inside)) = field.get("properties") { inside.as_slice() } else { &[] };
    let counted = inside.iter().filter(|(_, field)| !matches!(field.get("references"), Some(Y::Map(_))));
    counted.map(|(_, field)| 1 + nested(field)).sum::<usize>() + field.get("items").map_or(0, nested)
}

/// `structured_collections._parse_field_spec`. A field that Python would refuse, and one with a unit or a class of its own,
/// is Python's. `declared` are the fields of a row.
fn is_field(field: &Y, depth: usize, declared: &[(String, Y)]) -> Result<(), Refusal> {
    let Y::Map(parts) = field else { return Err(back(CollectionShape)) };
    require(depth <= MAX_DEPTH && parts.iter().all(|(name, _)| FIELD.contains(&name.as_str())), CollectionShape)?;
    let kind = type_of(field);
    let is_declared = |name: &String| declared.iter().any(|(other, _)| other == name);
    let is_sound = parts.iter().all(|(name, value)| match (name.as_str(), value) {
        ("type" | "description" | "link_kind", Y::Str(_)) | ("required", Y::Bool(_)) | ("items", Y::Map(_)) => true,
        ("enum", Y::Seq(choices)) => {
            // A number among the choices has more than one spelling.
            kind == "enum" && (1..=MAX_CHOICES).contains(&choices.len()) && choices.iter().all(|choice| matches!(choice, Y::Str(_)))
        }
        ("properties", Y::Map(inside)) => {
            (kind == "object" || inside.is_empty()) && inside.len() <= MAX_FIELDS && inside.iter().all(|(name, _)| is_name(name))
        }
        ("relation", Y::Str(relation)) => kind == "link" && !relation.trim().is_empty(),
        ("offset", Y::Str(offset)) => {
            kind == "datetime" && depth == 0 && declared.iter().any(|(name, field)| name == offset && type_of(field) == "string")
        }
        ("depends_on", Y::Seq(names)) => {
            names.len() <= MAX_FIELDS && names.iter().all(|name| matches!(name, Y::Str(name) if is_declared(name)))
        }
        ("references", Y::Map(_)) => true,
        _ => false,
    });
    require(is_sound && (kind != "enum" || field.get("enum").is_some()), CollectionShape)?;
    require(kind != "array" || field.get("items").is_some(), CollectionShape)?;
    if let Some(items) = field.get("items") {
        is_field(items, depth + 1, declared)?;
    }
    if let Some(Y::Map(inside)) = field.get("properties") {
        inside.iter().try_for_each(|(_, field)| is_field(field, depth + 1, declared))?;
    }
    Ok(())
}

/// Every reference of a field, each where a reader looks for one (`structured_collections._reference_slots`).
fn refers(name: &str, field: &Y, kind_of: &dyn Fn(&str) -> Option<Kind>) -> Result<Vec<Reference>, Refusal> {
    let mut found = Vec::new();
    let mut slots: Vec<(Vec<&str>, &Y)> = Vec::new();
    match (type_of(field), field.get("items")) {
        ("string", _) => slots.push((vec![name], field)),
        ("array", Some(items)) if type_of(items) == "string" => slots.push((vec![name], field)),
        ("array", Some(items)) if type_of(items) == "object" => {
            if let Some(Y::Map(inside)) = items.get("properties") {
                let texts = inside.iter().filter(|(_, field)| type_of(field) == "string");
                slots.extend(texts.map(|(member, field)| (vec![name, member.as_str()], field)));
            }
        }
        _ => {}
    }
    let is_single = type_of(field) == "string";
    for (path, slot) in &slots {
        let Some(Y::Map(said)) = slot.get("references") else { continue };
        require(said.iter().all(|(name, _)| name == "collection" || name == "key"), CollectionShape)?;
        let collection = text_at(said, "collection").filter(|id| canonical_uuid(id)).ok_or_else(|| back(CollectionShape))?;
        let key = match at(said, "key") {
            None => Vec::new(),
            Some(Y::Map(parts)) if !parts.is_empty() && is_single => {
                let part = |(name, source): &(String, Y)| {
                    let Y::Str(source) = source else { return None };
                    let kind = kind_of(source).filter(|kind| !matches!(kind, Kind::Link | Kind::Array | Kind::Object))?;
                    Some((name.clone(), source.clone(), kind))
                };
                parts.iter().map(part).collect::<Option<Vec<_>>>().ok_or_else(|| back(CollectionShape))?
            }
            Some(_) => return Err(back(CollectionShape)),
        };
        require(key.is_empty() || key.iter().any(|(_, source, _)| source == name), CollectionShape)?;
        // A dot in a name would read as the way to a property.
        require(path.iter().all(|part| !part.contains('.')), CollectionShape)?;
        found.push(Reference { path: path.join("."), collection: collection.to_owned(), key });
    }
    // One in any other place would be read by nobody.
    require(count(field) == found.len(), CollectionShape)?;
    Ok(found)
}

fn count(field: &Y) -> usize {
    let inside = if let Some(Y::Map(inside)) = field.get("properties") { inside.as_slice() } else { &[] };
    usize::from(field.get("references").is_some()) + inside.iter().map(|(_, field)| count(field)).sum::<usize>()
        + field.get("items").map_or(0, count)
}

impl Reference {
    /// `reference_declarations.require_target_shape`, for the caller that may read every collection.
    fn is_sound(&self, conn: &Connection, own: &str) -> Result<(), Refusal> {
        let query = "SELECT c.derived,m.schema_json,m.natural_key_json FROM collections c JOIN collection_manifests m \
                     ON m.collection_id=c.collection_id AND m.manifest_version=c.manifest_version WHERE c.collection_id=?";
        let found = conn.query_row(query, params![self.collection], |row| {
            Ok((row.get::<_, i64>(0)?, row.get::<_, String>(1)?, row.get::<_, String>(2)?))
        });
        let Some((0, schema, key)) = found.optional()? else { return Err(back(ArgsUnported)) };
        let (Some(schema), Some(J::Arr(key))) = (J::from_canonical(&schema), J::from_canonical(&key)) else {
            return Err(back(CollectionShape));
        };
        let kind = |name: &J| {
            let J::Str(name) = name else { return None };
            let kind = schema.get("fields")?.get(name)?.get("type")?;
            let kinds = [("string", Kind::String), ("date", Kind::Date), ("datetime", Kind::Datetime)];
            kinds.into_iter().find(|(text, _)| *kind == J::str(*text)).map(|(_, kind)| (name.clone(), kind))
        };
        let key = key.iter().map(kind).collect::<Option<Vec<_>>>().ok_or_else(|| back(ArgsUnported))?;
        let is_whole = if key.len() == 1 {
            self.key.is_empty()
        } else {
            let gives = |(name, kind): &(String, Kind)| {
                self.key.iter().any(|(part, source, held)| part == name && (held == kind || *source == self.path))
            };
            self.key.len() == key.len() && key.iter().all(gives)
        };
        require(is_whole && self.collection != own, ArgsUnported)
    }
}

/// `structured_collections.parse_subject`.
fn subject(said: Option<&Y>, schema: &Schema, profile: Profile) -> Result<(), Refusal> {
    let said = match said {
        None | Some(Y::Null) => return Ok(()),
        Some(Y::Map(said)) => said,
        Some(_) => return Err(back(CollectionShape)),
    };
    require(profile == Profile::Records && said.iter().all(|(name, _)| SUBJECT_PARTS.contains(&name.as_str())), CollectionShape)?;
    let kind = |name: &Y| {
        let Y::Str(name) = name else { return None };
        schema.specs.iter().find(|(field, _)| field == name).map(|(_, spec)| spec.kind)
    };
    let is_one = |name: &str, is_needed: bool, kinds: &[Kind]| match at(said, name) {
        None | Some(Y::Null) => !is_needed,
        Some(name) => kind(name).is_some_and(|kind| kinds.contains(&kind)),
    };
    let is_link = text_at(said, "field").is_some_and(|name| schema.links.iter().any(|(link, _)| link == name));
    let shown = match at(said, "show") {
        None => &[][..],
        Some(Y::Seq(shown)) => shown,
        Some(_) => return Err(back(CollectionShape)),
    };
    let is_shown = |(at, name): (usize, &Y)| {
        !shown[..at].contains(name) && kind(name).is_some_and(|kind| !matches!(kind, Kind::Link | Kind::Array | Kind::Object))
    };
    let is_sound = is_link
        && is_one("measure", true, &[Kind::Integer, Kind::Number])
        && is_one("state", false, &[Kind::Enum, Kind::String, Kind::Boolean, Kind::Integer])
        && is_one("order", false, &[Kind::Date, Kind::Datetime])
        && shown.len() <= MAX_SHOWN && shown.iter().enumerate().all(is_shown)
        && matches!(at(said, "recent"), None | Some(Y::Int(0..=MAX_RECENT)));
    require(is_sound, CollectionShape)
}

#[cfg(test)]
mod tests {
    use super::*;

    const FIELDS: &str = "a: {type: string}, day: {type: date}, l: {type: link}, n: {type: number}";

    fn field(text: &str) -> bool {
        let Ok(Y::Map(entries)) = yaml::parse(&format!("f: {text}\nall: {{{FIELDS}}}"), Mode::Frontmatter) else { return false };
        let (Some(field), Some(Y::Map(declared))) = (at(&entries, "f"), at(&entries, "all")) else { return false };
        let kind = |name: &str| (name == "a" || name == "f").then_some(Kind::String).or((name == "l").then_some(Kind::Link));
        is_field(field, 0, declared).is_ok() && refers("f", field, &kind).is_ok()
    }

    /// Catches a declaration that Python refuses, or that this engine does not keep, and that would be stored.
    #[test]
    fn a_field_is_declared_as_python_takes_it() {
        const ID: &str = "15dd81cd-9ae2-488c-bd9e-14771d86343e";
        let to = |more: &str| format!("references: {{collection: {ID}{more}}}");
        for (text, is_sound) in [
            ("{type: string}".to_owned(), true),
            ("{type: text}".to_owned(), true), // the reader of the schema refuses it
            ("{type: string, required: yes please}".to_owned(), false),
            ("{type: enum, enum: [new, worn]}".to_owned(), true),
            ("{type: enum}".to_owned(), false),
            ("{type: enum, enum: [1, 2]}".to_owned(), false),
            ("{type: string, enum: [new]}".to_owned(), false),
            ("{type: array}".to_owned(), false),
            ("{type: array, items: {type: link, relation: about}}".to_owned(), true),
            ("{type: string, relation: about}".to_owned(), false),
            ("{type: number, unit: gram}".to_owned(), false),
            ("{type: string, classification: location}".to_owned(), false),
            ("{type: datetime, offset: a}".to_owned(), true),
            ("{type: datetime, offset: day}".to_owned(), false),
            ("{type: array, items: {type: datetime, offset: a}}".to_owned(), false),
            ("{type: string, depends_on: [a]}".to_owned(), true),
            ("{type: string, depends_on: [gone]}".to_owned(), false),
            ("{type: string, properties: {p: {type: string}}}".to_owned(), false),
            ("{type: object, properties: {p: {type: string}}}".to_owned(), true),
            (format!("{{type: string, {}}}", to("")), true),
            (format!("{{type: array, items: {{type: string}}, {}}}", to("")), true),
            (format!("{{type: array, items: {{type: string, {}}}}}", to("")), false),
            (format!("{{type: number, {}}}", to("")), false),
            (format!("{{type: string, {}}}", to(", key: {one: f, two: a}")), true),
            (format!("{{type: string, {}}}", to(", key: {one: a}")), false),
            (format!("{{type: string, {}}}", to(", key: {one: f, two: l}")), false),
            (format!("{{type: string, {}}}", to(", path: here")), false),
            ("{type: string, references: {collection: Tools}}".to_owned(), false),
        ] {
            assert_eq!(field(&text), is_sound, "{text}");
        }
    }

    /// Catches a text that two readers of YAML take in two ways, and one that names its id oddly.
    #[test]
    fn a_header_has_one_reading_and_one_id() {
        let named = |text: &str| super::named(text, "evermatter_id", || Ok("drawn".to_owned())).ok();
        let id = "15dd81cd-9ae2-488c-bd9e-14771d86343e";
        let made = named("---\ntitle: a # b\n---\n\nBody\n---\n").unwrap();
        assert_eq!(made, ("---\ntitle: a # b\nevermatter_id: drawn\n---\n\nBody\n---\n".to_owned(), "drawn".to_owned()));
        for key in IDS {
            let text = format!("---\n{key}: {id}\n---\n");
            assert_eq!(named(&text), Some((text.clone(), id.to_owned())));
        }
        for text in [
            "---\nevermatter_id:\n---\n".to_owned(), "---\nevermatter_id: 12\n---\n".to_owned(),
            format!("---\nevermatter_id: {}\n---\n", id.to_uppercase()),
            format!("---\nevermatter_id: {id}\nexomem_id: {id}\n---\n"),
            "---\na: &x 1\n---\n".to_owned(), "---\na: *x\n---\n".to_owned(), "---\na: !!str 1\n---\n".to_owned(),
            "---\na: 1\na: 2\n---\n".to_owned(), "---\n<<: {a: 1}\n---\n".to_owned(), "---\na:\t1\n---\n".to_owned(),
            "---\r\na: 1\r\n---\r\n".to_owned(), "\u{feff}---\na: 1\n---\n".to_owned(), "---\n---\n".to_owned(),
            "a: 1\n".to_owned(),
        ] {
            assert!(named(&text).is_none(), "{text:?}");
        }
    }
}
