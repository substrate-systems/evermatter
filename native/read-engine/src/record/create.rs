//! The first row of a collection that it makes itself (`record_memory._append_creating`).
//!
//! One commit holds two transactions: the create of a minimal collection, drafted from the row, and the append of the
//! row. The append is the ordinary one, on the collection as the turn just stored it. The commit also leaves the intent
//! that names the marker to come, and Python publishes the collection after it (`save_follow_create.py`).

use rusqlite::Connection;
use serde::Deserialize;
use serde_json::{json, Map, Value};

use super::founded::{Facts, Founding, Names, Page};
use super::{
    append, is_plain, is_reason, object, planned, revise, stated, timeline, transition, values, Asker, Profile, Rules,
    MAX_ROWS,
};
use crate::calendar;
use crate::derive::pyjson::{dumps, UNICODE};
use crate::derive::unicode::{casefold, class, is_alnum, is_mark, is_space, nfkc, split_space, strip, Class};
use crate::derive::value::{load, Loaded, V};
use crate::fold::{title_key, Unicode};
use crate::json::J;
use crate::note::{back, require};
use crate::protocol::Reason::{ArgsUnported, CollectionShape, NameUnresolved, RegistrySkew, StoreClosed, StoreError};
use crate::read::canonical_uuid;
use crate::records::{from_value, header_text, Kind, Spec, State};
use crate::save::plan::{Plan, Turn};
use crate::save::terminal::dashed;
use crate::save::{Decision, Refusal, Request};
use crate::yaml::{self, Y};

/// The most columns of a line that PyYAML writes without a break.
const WIDTH: usize = 80;
/// The longest name of a field here. Python takes a longer one.
const MAX_NAME: usize = 64;

#[derive(Deserialize)]
struct Call {
    collection: String,
    item: Map<String, Value>,
    why: String,
    body: Option<String>,
    new_collection: Declared,
    #[serde(default, rename = "hold")]
    _hold: Option<bool>,
    #[serde(default, rename = "effective_at")]
    _effective_at: Option<String>,
    #[serde(default, rename = "detail")]
    _detail: Option<String>,
    #[serde(flatten)]
    other: Map<String, Value>,
}

/// A reference to another collection is Python's.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Declared {
    natural_key: Vec<String>,
}

pub fn is_asked(request: &Request) -> bool {
    request.args.get("new_collection").is_some_and(|declared| !declared.is_null())
}

pub fn record(request: &Request, store: &Connection) -> Result<Decision, Refusal> {
    let call: Call = serde_json::from_value(request.args.clone()).map_err(|_| back(ArgsUnported))?;
    let names = &call.new_collection.natural_key;
    let is_key = !names.is_empty() && names.iter().enumerate().all(|(at, name)| !name.is_empty() && !names[..at].contains(name));
    require(call.other.values().all(Value::is_null) && is_reason(&call.why) && is_key, ArgsUnported)?;
    require(is_plain(call.body.as_deref().unwrap_or_default()), ArgsUnported)?;
    let state = State::released(&request.state, &request.digests)?;
    let rules: Rules = stated(request, "record")?;
    request.agrees(rules.trail.leaves(store)?, "a registry or a manifest that the state was read from changed since")?;

    let title = strip(&call.collection).to_owned();
    require(is_title(&title, &state.ref_prefix), NameUnresolved)?;
    if is_taken(store, &title, &state.file_titles, request)? {
        // Python drops the declaration for a title that names a collection.
        let mut plan = append::record(&plain(request, &request.args, None)?, store)?.plan(request);
        made(&mut plan, J::Null);
        return Ok(Decision::Commit(Box::new(plan)));
    }
    // A path or a page that is retired may hide what is there from the caller.
    let retired = request.state.get("records").and_then(|records| records.get("tombstones"));
    require(retired.and_then(Value::as_array).is_some_and(Vec::is_empty), NameUnresolved)?;
    let facts: Option<Facts> = stated(request, "create")?;
    let facts = facts.ok_or_else(|| back(StoreClosed))?;
    require(facts.is_silent, ArgsUnported)?;
    let draft = Draft::of(request, call, title, facts, rules)?;
    draft.is_free(store)?;
    draft.founding.has_room(store, request.given.at_ns)?;
    Ok(Decision::Commit(Box::new(draft.plan(request))))
}

/// Tell the door which collection the call made, or none: Python logs no write of a call that declares one.
pub(super) fn made(plan: &mut Plan, id: J) {
    if let Some(J::Obj(saved)) = plan.intents.last_mut() {
        saved.push(("collection_made".to_owned(), id));
    }
}

/// Whether a text can only be the title of a collection (`collection_refs.names_a_manifest`).
fn is_title(title: &str, ref_prefix: &str) -> bool {
    !title.is_empty() && !title.starts_with(ref_prefix) && !title.contains(['/', '\\']) && !title.ends_with(".md")
        && !canonical_uuid(title) && title.chars().filter(char::is_ascii_hexdigit).count() != 32
}

/// Whether the store has a collection of this title that a row can go to.
fn is_taken(store: &Connection, title: &str, files: &[String], request: &Request) -> Result<bool, Refusal> {
    let key = title_key(title).ok_or_else(|| back(NameUnresolved))?;
    require(!files.contains(&key), NameUnresolved)?;
    let facts: Option<Facts> = stated(request, "create")?;
    let mut held = store.prepare(
        "SELECT c.type_name,m.manifest_text FROM collections c JOIN collection_manifests m \
         ON m.collection_id=c.collection_id AND m.manifest_version=c.manifest_version",
    )?;
    let mut held = held.query([])?;
    let control = request.control();
    let mut found = false;
    while let Some(row) = held.next()? {
        let (name, manifest): (String, String) = (row.get(0)?, row.get(1)?);
        let title = header_text(&manifest, "title", &control).and_then(|title| title_key(&title));
        if title.ok_or_else(|| back(NameUnresolved))? == key {
            // Python says of a collection of another type that it is one.
            require(facts.as_ref().is_none_or(|facts| facts.of.name == name), NameUnresolved)?;
            found = true;
        }
    }
    Ok(found)
}

/// The call as an ordinary append of the row, to the collection that `made` names by its id and its path.
fn plain(request: &Request, args: &Value, made: Option<(&str, &str, Vec<String>)>) -> Result<Request, Refusal> {
    let (mut args, mut state) = (args.clone(), request.state.clone());
    let given = &request.given;
    let mut ids = given.ids.clone();
    let broken = || back(StoreError);
    let args_of = args.as_object_mut().ok_or_else(broken)?;
    args_of.remove("new_collection");
    if let Some((id, path, left)) = made {
        args_of.insert("collection".to_owned(), json!(path));
        let admitted = state.get_mut("records").and_then(|records| records.get_mut("admitted"));
        admitted.and_then(Value::as_array_mut).ok_or_else(broken)?.push(json!(id));
        ids = left;
    }
    // The append reads the call, the state and what is given. The store is the connection that it runs on.
    serde_json::from_value(json!({
        "id": request.id, "token": request.token.as_str(), "command": "add_record", "args": args, "state": state,
        "budget_ms": request.budget_ms,
        "digests": {"governance": request.digests.governance, "due_state": null, "access": null, "registry": null},
        "principal": {"kind": "owner", "is_owner": true, "hash": "", "unrestricted": true},
        "store": {
            "root": request.store.root, "store_id": request.store.store_id, "instance_id": request.store.instance_id,
            "gate": {"lock": request.store.gate.lock, "state": request.store.gate.state}, "files": {},
        },
        "given": {
            "at_ns": given.at_ns, "turn_ns": given.turn_ns, "day": given.day, "release": given.release,
            "audience": given.audience, "surface": given.surface, "request_id": given.request_id,
            "receipt_id": given.receipt_id, "idempotency_key": given.idempotency_key, "ids": ids,
        },
    }))
    .map_err(|_| broken())
}

/// The collection as the row declares it.
struct Draft {
    founding: Founding,
    title: String,
    append: Request,
}

impl Draft {
    fn of(request: &Request, call: Call, title: String, facts: Facts, rules: Rules) -> Result<Draft, Refusal> {
        let unicode = Unicode::named(&rules.unicode).ok_or_else(|| back(RegistrySkew))?;
        let order: Vec<String> = stated(request, "fields_in_order").map_err(|_| back(ArgsUnported))?;
        let is_whole = order.len() == call.item.len() && order.iter().all(|name| call.item.contains_key(name));
        require(is_whole, ArgsUnported)?;
        let natural_key = call.new_collection.natural_key;
        let mut fields = Vec::new();
        let mut given = Vec::new();
        for name in order {
            require(fields.iter().all(|(other, _)| *other != name), ArgsUnported)?;
            let value = from_value(&call.item[&name]).ok_or_else(|| back(ArgsUnported))?;
            fields.push((name.clone(), kind(&value).ok_or_else(|| back(ArgsUnported))?));
            given.push((name, value));
        }
        for name in &natural_key {
            if fields.iter().all(|(other, _)| other != name) {
                fields.push((name.clone(), Kind::String));
            }
        }
        require(fields.len() <= facts.bounds.fields, ArgsUnported)?;
        let reserved = stated::<revise::Rules>(request, "fields")?.reserved;
        for (at, (name, _)) in fields.iter().enumerate() {
            let folded = casefold(name);
            let is_twin = fields[..at].iter().any(|(other, _)| casefold(other) == folded);
            let is_kept = rules.excluded.contains(&folded) || reserved.contains(name);
            require(is_field(name) && !is_twin && !is_kept, ArgsUnported)?;
        }
        let specs = fields.iter().map(|(name, kind)| {
            let spec = json!({"type": type_name(*kind)?, "required": natural_key.contains(name)});
            Some((name.clone(), serde_json::from_value::<Spec>(spec).ok()?))
        });
        let specs = specs.collect::<Option<Vec<_>>>().ok_or_else(|| back(ArgsUnported))?;
        values::checked(&specs, given)?;

        let name = facts.names.folder(&title, unicode).ok_or_else(|| back(ArgsUnported))?;
        let manifest = format!("{}{name}{}", facts.path.0, facts.path.1);
        let folder = manifest.rsplit_once('/').ok_or_else(|| back(CollectionShape))?.0.to_owned();
        let mut ids = request.given.ids();
        let id = dashed(ids.take()?)?;
        let (transition, basis) = (transition(ids.take()?), dashed(ids.take()?)?);
        let mut left = Vec::new();
        while let Ok(id) = ids.take() {
            left.push(id.to_owned());
        }
        // It names a publication that is over when the page is written, so it has no place among the ids that stay.
        let token = left.pop().filter(|_| !left.is_empty()).ok_or(Refusal::NoIds)?;
        let line = scalar(&title, "title: ".len()).ok_or_else(|| back(ArgsUnported))?;
        let own = own_part(&natural_key, &fields).ok_or_else(|| back(ArgsUnported))?;
        let [before, between, after] = &facts.text;
        let text = format!("{before}{id}{between}{line}{after}{own}---\n");
        let source = format!("{folder}/{}", source(after).ok_or_else(|| back(CollectionShape))?);
        let page = {
            let title = shown(&title).ok_or_else(|| back(ArgsUnported))?;
            let [before, between, after] = &facts.view;
            Page { head: format!("{before}{id}{between}{title}{after}{own}"), tail: "---\n".to_owned() }
        };
        let none = || J::Arr(Vec::new());
        Ok(Draft {
            append: plain(request, &request.args, Some((&id, &manifest, left)))?,
            title,
            founding: Founding {
                vault: rules.vault,
                profile: Profile::Records,
                pages: vec![format!("{source}/_summary.md")],
                schema: object(vec![
                    ("natural_key", J::Arr(natural_key.iter().map(J::str).collect())), ("fields", schema(&natural_key, &fields)),
                ]).canonical(),
                governance: J::obj([("classes", none()), ("projects", none()), ("tags", none())]).canonical(),
                page,
                references: Vec::new(),
                heirs: Vec::new(),
                is_dated: false,
                is_scaffolded: true,
                is_automatic: true,
                warnings: Vec::new(),
                arguments: J::obj([
                    ("manifest_text", J::str(&text)), ("why", J::str(&call.why)), ("scaffold", J::Bool(true)),
                    ("automatic", J::Bool(true)),
                ]),
                why: call.why,
                request_id: format!("{}:create", request.given.request_id),
                actor: request.given.audience.clone(),
                facts, id, folder, manifest, source, natural_key, fields, text, transition, basis, token,
            },
        })
    }

    /// Whether nothing stands against the collection. Python answers a row that was served before.
    fn is_free(&self, conn: &Connection) -> Result<(), Refusal> {
        self.founding.is_free(conn)?;
        let served = "SELECT EXISTS(SELECT 1 FROM txns WHERE request_id=?)";
        let is_served: bool = conn.query_row(served, [&self.append.given.request_id], |row| row.get(0))?;
        require(!is_served, ArgsUnported)
    }

    fn plan(self, request: &Request) -> Plan {
        let (manifest, id) = (self.founding.manifest.clone(), J::str(&self.founding.id));
        let mut plan = planned(request, "append", &manifest, true, Box::new(move |tx, turn| self.commit(tx, turn)));
        made(&mut plan, id);
        plan
    }

    /// Store the collection, its first row and the intent, and give the answer of the call (`_created_reply`).
    fn commit(self, tx: &Connection, turn: &Turn) -> Result<J, Refusal> {
        self.is_free(tx).and_then(|()| self.founding.has_room(tx, turn.at_ns)).map_err(|_| Refusal::Conflict)?;
        let taken = "SELECT m.manifest_text FROM collections c JOIN collection_manifests m \
                     ON m.collection_id=c.collection_id AND m.manifest_version=c.manifest_version LIMIT ?";
        let mut held = tx.prepare(taken)?;
        let held = held.query_map([MAX_ROWS as i64], |row| row.get(0))?.collect::<rusqlite::Result<Vec<String>>>()?;
        let (key, control) = (title_key(&self.title), self.append.control());
        let title = |manifest: &String| header_text(manifest, "title", &control).and_then(|title| title_key(&title));
        if held.iter().any(|manifest| title(manifest) == key) {
            return Err(Refusal::Conflict);
        }
        let founded = self.founding.store(tx, &timeline::written(turn.at_ns))?;
        let row = append::record(&self.append, tx)?.commit(tx, turn, &Asker::of(&self.append))?;
        self.founding.leave(tx, &founded)?;
        let J::Obj(mut reply) = row else { return Err(back(StoreError)) };
        // The pages of a collection that is not served yet are no news.
        reply.retain(|(name, _)| name != "warnings");
        let list = |names: Vec<&str>| J::Arr(names.into_iter().map(J::str).collect());
        reply.push(("automatic".to_owned(), J::Bool(true)));
        reply.push(("created_collection".to_owned(), J::obj([
            ("collection_id", J::str(&self.founding.id)),
            ("title", J::str(&self.title)),
            ("manifest_path", J::str(&self.founding.manifest)),
            ("natural_key", list(self.founding.natural_key.iter().map(String::as_str).collect())),
            ("fields", list(self.founding.fields.iter().map(|(name, _)| name.as_str()).collect())),
        ])));
        Ok(J::Obj(reply))
    }

}

/// `item_schema.fields` as the store keeps it.
fn schema(natural_key: &[String], fields: &[(String, Kind)]) -> J {
    J::Obj(fields.iter().map(|(name, kind)| {
        let mut spec = vec![("type", J::str(type_name(*kind).unwrap_or_default()))];
        if natural_key.contains(name) {
            spec.push(("required", J::Bool(true)));
        }
        (name.clone(), object(spec))
    }).collect())
}

/// `automatic_collection._field_type`, for a value that says its type.
fn kind(value: &J) -> Option<Kind> {
    match value {
        J::Bool(_) => Some(Kind::Boolean),
        J::Int(_) | J::Float(_) => Some(Kind::Number),
        J::Str(text) if calendar::iso_date(text).is_some_and(|day| day.iso() == *text) => Some(Kind::Date),
        J::Str(_) => Some(Kind::String),
        J::Null | J::Big(_) | J::Arr(_) | J::Obj(_) => None,
    }
}

fn type_name(kind: Kind) -> Option<&'static str> {
    match kind {
        Kind::Boolean => Some("boolean"),
        Kind::Number => Some("number"),
        Kind::Date => Some("date"),
        Kind::String => Some("string"),
        _ => None,
    }
}

/// Whether a name of a field is written alike with and without `allow_unicode`.
fn is_field(name: &str) -> bool {
    let is_edge = |letter: Option<char>| letter.is_some_and(|letter| letter.is_ascii_alphanumeric() || letter == '_');
    name.len() <= MAX_NAME && is_edge(name.chars().next()) && is_edge(name.chars().last())
        && name.chars().all(|letter| letter.is_ascii_alphanumeric() || matches!(letter, '_' | '-' | ' '))
}

/// The part of the manifest that the row declares, as `yaml.safe_dump` writes it below `item_schema`.
fn own_part(natural_key: &[String], fields: &[(String, Kind)]) -> Option<String> {
    let mut text = "  natural_key:\n".to_owned();
    for name in natural_key {
        text += &format!("  - {}\n", scalar(name, 4)?);
    }
    text += "  fields:\n";
    for (name, kind) in fields {
        text += &format!("    {}:\n      type: {}\n", scalar(name, 4)?, type_name(*kind)?);
        if natural_key.contains(name) {
            text += "      required: true\n";
        }
    }
    Some(text)
}

/// The folder of the rows, from the manifest's own text of `storage.source`.
fn source(after: &str) -> Option<&str> {
    after.lines().find_map(|line| line.strip_prefix("  source: "))
}

/// Whether Python and this engine agree on what a character is: no control, no format and no space but the plain one.
fn is_known(letter: char) -> bool {
    let is_mark_of_text = |letter| {
        matches!(letter, '\u{a1}'..='\u{ac}' | '\u{ae}'..='\u{bf}' | '\u{2010}'..='\u{2027}' | '\u{2030}'..='\u{205e}'
            | '\u{3001}'..='\u{3003}' | '\u{3008}'..='\u{3011}' | '\u{3014}'..='\u{301f}' | '\u{30fb}')
    };
    (' '..='~').contains(&letter)
        || (!letter.is_ascii() && (is_alnum(letter) || is_mark(letter) || class(letter) == Class::Symbol || is_mark_of_text(letter)))
}

impl Names {
    /// `vault.sanitize_title_filename`, for a title that it neither cuts nor takes a hidden character from.
    fn folder(&self, title: &str, unicode: Unicode) -> Option<String> {
        if !title.chars().all(|letter| is_known(letter) && !unicode.predates(letter)) {
            return None;
        }
        let mut kept = String::new();
        for letter in nfkc(title).chars() {
            if is_space(letter) || self.reserved.contains(letter) {
                kept.push(' ');
            } else if is_known(letter) {
                kept.push(letter);
            } else {
                return None;
            }
        }
        let name = split_space(&nfkc(&kept)).collect::<Vec<_>>().join(" ");
        if name.chars().count() > self.max_length {
            return None;
        }
        let name = name.trim_end_matches(['.', ' ']);
        let stem = name.split('.').next()?.to_lowercase();
        // A folder that starts so is one of the vault's own, or hidden.
        let is_plain = !name.is_empty() && !name.starts_with(['_', '.']) && !self.devices.contains(&stem);
        is_plain.then(|| name.to_owned())
    }
}

/// A text as `yaml.safe_dump` with `allow_unicode` writes it after `before` columns: plain or in single quotes, on one
/// line. None for a text that needs another form.
pub(super) fn scalar(text: &str, before: usize) -> Option<String> {
    let letters: Vec<char> = text.chars().collect();
    let is_edged = letters.first().is_none_or(|first| *first == ' ') || letters.last() == Some(&' ');
    if is_edged || !letters.iter().all(|letter| is_known(*letter)) {
        return None;
    }
    let ends = |at: Option<&char>| at.is_none_or(|letter| *letter == ' ');
    let is_indicator = |(at, letter): (usize, &char)| {
        let is_followed = ends(letters.get(at + 1));
        if at == 0 {
            "#,[]{}&*!|>'\"%@`".contains(*letter) || (matches!(letter, '?' | ':' | '-') && is_followed)
        } else {
            (*letter == ':' && is_followed) || (*letter == '#' && letters[at - 1] == ' ')
        }
    };
    let is_text = match yaml::resolve(text) {
        Ok(Y::Str(_)) => true,
        Ok(_) => false,
        Err(_) => return None,
    };
    let has_indicator = text.starts_with("---") || text.starts_with("...") || letters.iter().enumerate().any(is_indicator);
    let written = if is_text && !has_indicator { text.to_owned() } else { format!("'{}'", text.replace('\'', "''")) };
    (before + written.chars().count() <= WIDTH).then_some(written)
}

/// `vault.yaml_scalar`: the text as it stands where YAML reads it back as itself, and in quotes otherwise.
fn shown(text: &str) -> Option<String> {
    let is_plain = !text.contains([':', '#', '[', ']', '{', '}', ',', '\n', '\r'])
        && matches!(load(text).ok()?, Loaded::Value { value: V::Str(read), .. } if read == text);
    Some(if is_plain { text.to_owned() } else { dumps(&J::str(text), UNICODE) })
}

/// A proof's way in. `native/test_record_create.py` records what Python stores for each call, as
/// `native/test_record_saves.py` does, and gives the titles whose forms it compares.
#[cfg(test)]
mod proof {
    use std::path::{Path, PathBuf};

    use super::*;
    use crate::derive::pyjson::UNICODE_COMPACT;
    use crate::save::plan::Committed;

    fn folder() -> PathBuf {
        PathBuf::from(std::env::var_os("EVERMATTER_RECORD_CAPTURES").expect("the folder of captures"))
    }

    fn read(path: &Path) -> Value {
        serde_json::from_slice(&std::fs::read(path).expect("the file")).expect("the file is JSON")
    }

    fn saved(capture: &Path) -> Result<J, Refusal> {
        let call = read(capture);
        let mut store = Connection::open(capture.with_extension("sqlite"))?;
        store.execute_batch("PRAGMA foreign_keys = ON; PRAGMA recursive_triggers = ON;")?;
        let mut given = call["given"].clone();
        given["turn_ns"] = Value::Null;
        let request: Request = serde_json::from_value(json!({
            "id": "s1", "token": "0188c4a0b0007abc8def012345678901", "command": "add_record", "args": call["args"],
            "digests": {"due_state": null, "governance": "g", "access": null, "registry": null},
            "budget_ms": 60_000, "state": call["state"], "given": given,
            "principal": {"kind": "owner", "is_owner": true, "hash": "owner", "unrestricted": true},
            "store": {"root": "/s", "store_id": "a", "instance_id": "b", "gate": {"lock": "/g", "state": "/h"}, "files": {}},
        })).expect("the capture gives a request");
        let Decision::Commit(plan) = super::super::add_record(&request, &store)? else { panic!("no plan") };
        assert!(plan.writes.is_empty() && plan.derived.is_none() && plan.meta.is_empty() && !plan.collection_free);
        if let Some(change) = call["between"].as_str() {
            store.execute_batch(change).expect("the change of another writer");
        }
        if let Some(made) = call["folder_between"].as_str() {
            std::fs::create_dir_all(made).expect("the folder of another writer");
        }
        let turn = Turn { revision: 0, at_ns: call["given"]["at_ns"].as_i64().expect("a clock") };
        let tx = store.transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)?;
        let records = plan.records.expect("a row")(&tx, &turn)?;
        tx.commit()?;
        let terminal = (plan.finish)(&Committed { revision: 0, records });
        Ok(J::obj([("terminal", terminal), ("intents", J::Arr(plan.intents))]))
    }

    #[test]
    #[ignore = "native/test_record_create.py records the calls and runs it"]
    fn save_the_captures() {
        let captures = std::fs::read_dir(folder()).expect("the folder").map(|entry| entry.expect("an entry").path());
        for capture in captures.filter(|path| path.extension().is_some_and(|end| end == "json")) {
            eprintln!("{}", capture.display());
            let made = saved(&capture).unwrap_or_else(|refusal| J::obj([("refused", J::str(refusal.as_str()))]));
            std::fs::write(capture.with_extension("made"), dumps(&made, UNICODE_COMPACT)).expect("the answer is written");
        }
    }

    /// Of each title: the name of its folder and its two spellings, or null for one that goes back to Python.
    #[test]
    #[ignore = "native/test_record_create.py gives the titles and runs it"]
    fn spell_the_titles() {
        let given = read(&folder().join("titles.in"));
        let names: Names = serde_json::from_value(given["names"].clone()).expect("the rules of a name");
        let unicode = Unicode::named(given["unicode"].as_str().expect("a version")).expect("a version that is known");
        let titles = given["titles"].as_array().expect("titles").iter().map(|title| {
            let title = title.as_str().expect("a title");
            let spelled = || {
                Some(J::Arr(vec![
                    J::Str(names.folder(title, unicode)?), J::Str(scalar(title, "title: ".len())?), J::Str(shown(title)?),
                ]))
            };
            spelled().unwrap_or(J::Null)
        });
        std::fs::write(folder().join("titles.out"), dumps(&J::Arr(titles.collect()), UNICODE_COMPACT)).expect("the forms");
    }
}
