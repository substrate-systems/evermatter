//! A new page whose text the caller writes, before its save: the call, its path, its text, and what the page is
//! (`create_file.create_file`, `semantic_writes.preflight_creation`).

use std::collections::{BTreeMap, BTreeSet};

use rusqlite::{params, Connection};
use serde::Deserialize;
use serde_json::{json, Map, Value};

use super::args::is_plain;
use super::links::{connecting, named_before, names_itself, written};
use super::names::{is_plain as is_plain_path, settled, Resolver};
use super::naming::{beside, named, Naming};
use super::page::{check, is_reviewed, read_text, reads_whole, Side, READ_WRITE};
use super::relations::{naming, Direction, Others, Relations};
use super::review::{base64url, fingerprint};
use super::routing::{strings, Basis};
use super::rules::{Class, Rules};
use super::stated::{gained, rows, stated};
use super::{back, clock, require, units, Vault};
use crate::derive::inputs::Inputs;
use crate::derive::page::{stem, Page};
use crate::derive::parse::Reading;
use crate::derive::resolve::Found;
use crate::derive::text::{lines, Fence};
use crate::derive::unicode::{casefold, nfkc, strip};
use crate::derive::units::Heading;
use crate::derive::value::V;
use crate::edge::text::filed::{headed, identified};
use crate::json::J;
use crate::protocol::Reason::{ArgsUnported, Governance, NameUnresolved, PageUnported};
use crate::save::terminal::dashed;
use crate::save::{Given, Refusal, Request};
use crate::sha256::hex_digest;

/// The operation of the public tool that this module takes.
const ASKED: &str = "files.create";
/// How the token and the receipt name the save and its writer.
pub const OPERATION: &str = "tier2_create";
pub const WRITER: &str = "create_file";
/// `creation_draft._TOKEN_VERSION`, and the version of the receipt.
const TOKEN_VERSION: i64 = 3;
const RECEIPT_VERSION: i64 = 2;
const ENDING: &str = ".md";

/// Whether the call asks for a new page. Any other call is an append, or goes back there.
pub fn is_asked(args: &Value) -> bool {
    args.get("operation").and_then(Value::as_str) == Some(ASKED)
}

/// A call as the public tool spells it, which leaves out what has its default. A field that this engine does not know
/// gives the call back.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Wire {
    #[allow(dead_code)] // `is_asked` has read it
    operation: String,
    arguments: Arguments,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Arguments {
    path: String,
    #[serde(default)]
    content: String,
    frontmatter: Option<Map<String, Value>>,
}

impl Arguments {
    /// The call, with the one field of its header. A map does not keep the order of two, which the page has.
    fn of(args: &Value) -> Result<(String, String, Option<(String, String)>), Refusal> {
        let Arguments { path, content, frontmatter } =
            Wire::deserialize(args).map_err(|_| back(ArgsUnported))?.arguments;
        let Some(fields) = frontmatter else { return Ok((path, content, None)) };
        let mut fields = fields.into_iter();
        match (fields.next(), fields.next()) {
            (Some((name, Value::String(value))), None) if is_name(&name) => Ok((path, content, Some((name, value)))),
            _ => Err(back(ArgsUnported)),
        }
    }
}

/// Whether a header may hold the name without quotes, whatever YAML reads in it. `Text::read` finds a name that YAML
/// takes for no text.
fn is_name(name: &str) -> bool {
    name.starts_with(|c: char| c.is_ascii_alphabetic())
        && name.chars().all(|c| c.is_ascii_alphanumeric() || matches!(c, '_' | '-'))
}

/// What Python states for such a page alone (`evermatter.save_state_files`).
#[derive(Deserialize)]
struct Stated {
    filed: Folders,
}

#[derive(Deserialize)]
struct Folders {
    /// The folders that take a page of the caller without a word, each with the row that the index pages count its
    /// pages in, and the folder below that row.
    folders: BTreeMap<String, (Option<String>, Option<String>)>,
    /// The types of a page that declares a collection.
    manifests: BTreeSet<String>,
    /// The fields whose value Python checks or keeps to itself, and those that lead to other pages, folded.
    kept: BTreeSet<String>,
    leading: BTreeSet<String>,
}

impl Folders {
    /// Refuses a header with a field for which Python does more than to store it.
    fn check(&self, fields: &V) -> Result<(), Refusal> {
        let V::Map(fields) = fields else { return Err(back(PageUnported)) };
        for (name, value) in fields {
            let name = casefold(strip(name.as_str().ok_or_else(|| back(PageUnported))?));
            require(!self.kept.contains(&name), PageUnported)?;
            require(!self.leading.contains(&name) || !value.truthy(), PageUnported)?;
        }
        Ok(())
    }
}

/// How the index pages count the new page.
pub struct Counted {
    pub row: Option<String>,
    pub below: Option<String>,
}

/// What the page is to Python's contract (`preflight.applicability`).
pub enum Kind {
    /// A compiled note among the current knowledge, whose creation leaves a receipt.
    Compiled(Box<Compiled>),
    /// A page with a type, whose place the index pages name, and one without any.
    Structural,
    Unread,
}

/// What a compiled note has beside its page.
pub struct Compiled {
    pub side: Side,
    /// The relations that connect the note, or how many pages its text links to.
    pub connecting: (&'static str, Vec<(Direction, J)>),
    pub linked: usize,
    pub rejected: Vec<J>,
    /// The collection that the note may belong to.
    pub route: Option<J>,
    pub receipt_path: String,
    pub fingerprint: String,
    pub token: String,
    pub sealed: String,
}

pub struct Draft {
    pub path: String,
    pub counted: Counted,
    /// The time of the save, and the same to the second.
    pub at: String,
    pub second: String,
    pub text: String,
    /// The name of the field that the caller gave apart from the text.
    pub field: Option<String>,
    pub reading: Reading,
    pub after: String,
    pub kind: Kind,
    /// See `links::named_before`.
    pub named_before: Option<Vec<String>>,
    pub basis: Basis,
}

/// The path of the new page (`vault.resolve_under_vault`), which is below the managed folder also where the caller
/// leaves that folder out. Its folder is one that Python stated and that has a page of the store, so that the folder is
/// still there when the page's file comes. Its name is one that Python changes nothing in, and that nothing else has.
fn place(
    store: &Connection, inputs: &Inputs, rules: &Rules, names: &Naming, filed: &Folders, written: &str,
) -> Result<(String, Counted), Refusal> {
    let path = strip(written);
    require(is_plain_path(path) && path.ends_with(ENDING) && !path.contains(':'), NameUnresolved)?;
    let path = if inputs.layout.is_full_path(path) { path.to_owned() } else { inputs.layout.join(path) };
    let (folder, name) = path.rsplit_once('/').ok_or_else(|| back(PageUnported))?;
    require(!path.starts_with(&rules.entities) && path != rules.log, PageUnported)?;
    let (row, below) = filed.folders.get(folder).ok_or_else(|| back(PageUnported))?;
    let inside = "SELECT EXISTS (SELECT 1 FROM store_pages WHERE path > ?1 || '/' AND path < ?1 || '0' \
                  AND instr(substr(path, length(?1) + 2), '/') = 0)";
    require(store.query_row(inside, params![folder], |row| row.get(0))?, PageUnported)?;
    let bare = name.strip_suffix(ENDING).unwrap_or(name);
    let is_own = names.corrected(bare) == bare && names.fitted(bare, 1).is_some_and(|(kept, _)| kept == bare);
    require(is_own && names.is_plain(bare), PageUnported)?;
    let key = |name: &str| casefold(&nfkc(name));
    require(!beside(store, folder)?.contains(&key(name)), NameUnresolved)?;
    let is_loose = |held: &String| {
        held.rsplit_once('/').is_some_and(|(around, held)| key(around) == key(folder) && key(held) == key(name))
    };
    require(!inputs.loose_files.iter().any(is_loose), NameUnresolved)?;
    Ok((path.clone(), Counted { row: row.clone(), below: below.clone() }))
}

/// The caller's text as Python stores its links (`vault.normalize_body_wikilinks`), which reads the header like the rest.
fn relinked(text: &str, names: &Resolver, inputs: &Inputs, rules: &Rules) -> Result<String, Refusal> {
    // Code with other line ends than a page has is not proven to hide the same links.
    require(!text.contains('\r') || !text.contains("[[") || !text.contains(['`', '~', '\t']), PageUnported)?;
    let written = written(text, names.names(), &inputs.layout, &rules.editor)?;
    require(written.warnings.is_empty(), NameUnresolved)?;
    Ok(written.text)
}

/// Refuses a name or a title that a link could then take for this page or for another one. Python never gives one to a
/// page that it names itself, and what it tells of one here is not worked out.
fn is_free(store: &Connection, names: &Resolver, inputs: &Inputs, path: &str, title: &str) -> Result<(), Refusal> {
    let own = stem(path);
    require(named(store, own)?.is_empty(), NameUnresolved)?;
    for word in [own, title] {
        require(names.names().titled(word)?.is_empty() && names.names().stemmed(word)?.is_empty(), NameUnresolved)?;
    }
    require(matches!(names.names().find(own, &inputs.layout)?, Found::Nothing(_)), NameUnresolved)
}

pub fn draft(request: &Request, vault: &Vault, store: &Connection) -> Result<Draft, Refusal> {
    let (inputs, rules, given) = (&*vault.inputs, &vault.rules, &request.given);
    require(inputs.policy.scopes.is_empty(), Governance)?; // an access policy: Python makes the save
    let (path, content, field) = Arguments::of(&request.args)?;
    let Stated { filed: folders } = request.stated("note")?;
    let new = rules.new.as_ref().ok_or_else(|| back(PageUnported))?;
    let is_text = |text: &str| is_plain(text, rules) && !text.replace("\r\n", "\n").contains('\r');
    require(is_text(&content) && !content.starts_with('\u{feff}'), PageUnported)?;
    settled(store, inputs, rules)?;
    let mut names = Resolver::over(store, inputs, rules)?;
    let (path, counted) = place(store, inputs, rules, &new.names, &folders, &path)?;
    let text = relinked(&content, &names, inputs, rules)?;
    let [at, second] = clock(given)?;
    let text = match &field {
        Some((name, value)) => {
            require(is_text(value) && !folders.kept.contains(&casefold(name)), ArgsUnported)?;
            // A second header in the text would be a part of the page's words.
            require(!text.starts_with("---"), PageUnported)?;
            headed(name, value, &second, &text).ok_or_else(|| back(ArgsUnported))?
        }
        None => text,
    };

    let place = inputs.place(store, &path)?;
    let bare = read_text(text.clone(), place, inputs)?;
    require(bare.is_valid && bare.is_strict && bare.reads_the_same(), PageUnported)?;
    folders.check(&bare.fields)?;
    if let Some((name, value)) = &field {
        let is_it = bare.fields.get(name).and_then(V::as_str) == Some(value.as_str());
        require(is_it, ArgsUnported)?;
    }
    let is_compiled = match bare.fields.get("type") {
        None => None,
        Some(V::Str(written)) => {
            require(!strip(written).is_empty() && casefold(strip(written)) == *written, PageUnported)?;
            let meaning = rules.note_type(written);
            // The other known types with rules of their own have a door of their own too.
            let is_open = meaning.is_none_or(|own| !own.is_profile && !own.is_raw && own.is_compiled == own.takes_units);
            require(is_open && !folders.manifests.contains(written), PageUnported)?;
            Some(meaning.is_some_and(|own| own.is_compiled))
        }
        Some(_) => return Err(back(PageUnported)),
    };

    if is_compiled == Some(true) {
        require(bare.semantics.is_some(), PageUnported)?;
        let id = dashed(given.ids().take()?)?;
        // Python stores such a page with line feeds and a last line end, and answers the hash of the text before that.
        // The daily audit takes the hash of an answer for the one of the page, so a text that would change goes back.
        require(text.ends_with('\n'), PageUnported)?;
        let text = identified(&text, (&new.id_field, &id)).ok_or_else(|| back(PageUnported))?;
        compiled(Taken { vault, store, given, path, counted, clock: [at, second], text, field }, &mut names, id)
    } else {
        let taken = Taken { vault, store, given, path, counted, clock: [at, second], text, field };
        plain(taken, &mut names, is_compiled.is_some())
    }
}

/// A page whose bytes are known.
struct Taken<'a> {
    vault: &'a Vault,
    store: &'a Connection,
    given: &'a Given,
    path: String,
    counted: Counted,
    clock: [String; 2],
    text: String,
    field: Option<(String, String)>,
}

impl Taken<'_> {
    fn reading(&self) -> Result<Reading, Refusal> {
        read_text(self.text.clone(), self.vault.inputs.place(self.store, &self.path)?, &self.vault.inputs)
    }

    fn drafted(self, reading: Reading, kind: Kind, named_before: Option<Vec<String>>, basis: Basis) -> Draft {
        let [at, second] = self.clock;
        Draft {
            after: hex_digest(self.text.as_bytes()),
            path: self.path,
            counted: self.counted,
            at,
            second,
            text: self.text,
            field: self.field.map(|(name, _)| name),
            reading,
            kind,
            named_before,
            basis,
        }
    }
}

/// A page of a compiled type, for which Python asks what connects it. One that nothing connects goes back.
fn compiled(taken: Taken, names: &mut Resolver, id: String) -> Result<Draft, Refusal> {
    let (store, inputs, rules, path) = (taken.store, &*taken.vault.inputs, &taken.vault.rules, taken.path.clone());
    let reading = taken.reading()?;
    let place = inputs.place(store, &path)?;
    let page = Page::new(&path, place, &reading, inputs)?;
    check(&page, rules)?;
    is_free(store, names, inputs, &path, &page.title)?;
    names.add(&path, &page.title);
    let side = Side::of(&page, rules)?;
    let mut others = Others::new(store, inputs, rules);
    let relating = naming(store, &path, &page.title, inputs)?;
    let stated = stated(store, (&page, &side), &relating, names.names(), &mut others)?;
    let relations = Relations::of([].iter(), stated, &side, &mut others)?;
    // A relation that Python asks about first goes back.
    let told = rows(&page, rules)?.0;
    gained(None, (&told, &side), names.names(), &mut others)?;
    let related = relations.connecting();
    let units = units(&page)?;
    require(place.routed && side.id == id && !units.is_empty() && is_reviewed(&page, rules)?, PageUnported)?;
    let (route, basis) = rules.routing.advice(store, &page, &side, &units, rules)?;
    let linked = if related.1.is_empty() { connecting(store, &page, rules, names.names())? } else { 0 };
    require(!related.1.is_empty() || linked > 0, PageUnported)?;
    require(!names_itself(&page, rules, names.names())?, NameUnresolved)?;
    let token = json!({
        "version": TOKEN_VERSION, "writer": WRITER, "operation": OPERATION, "destination": path,
        "render_date": taken.given.day, "render_stamp": taken.clock[1], "registrations": [], "vocabulary_binding": null,
    });
    let token = base64url(token.to_string().as_bytes());
    let fingerprint = fingerprint(&id, &reading.stored);
    let sealed = json!({
        "schema_version": RECEIPT_VERSION, "draft_id": id, "destination": path, "content_fingerprint": fingerprint,
        "draft_token_hash": hex_digest(token.as_bytes()),
    });
    let named_before = named_before(None, &page, rules, names.names())?;
    let kind = Kind::Compiled(Box::new(Compiled {
        side,
        connecting: related,
        linked,
        rejected: relations.rejected(),
        route,
        receipt_path: format!("{}/{id}.json", rules.reviews),
        fingerprint,
        token,
        sealed: hex_digest(sealed.to_string().as_bytes()),
    }));
    Ok(taken.drafted(reading, kind, named_before, basis))
}

/// A page of another type, or of none. It gets no identity, and Python reads it only for its faults: one with a unit, a
/// relation or a word to its caller goes back.
fn plain(taken: Taken, names: &mut Resolver, has_type: bool) -> Result<Draft, Refusal> {
    let (store, inputs, rules, path) = (taken.store, &*taken.vault.inputs, &taken.vault.rules, taken.path.clone());
    let reading = taken.reading()?;
    let place = inputs.place(store, &path)?;
    let page = Page::new(&path, place, &reading, inputs)?;
    check_plain(&page, rules)?;
    let class = match page.field("status") {
        None | Some(V::Null) => rules.class(None),
        Some(V::Str(status)) => rules.class(Some(status)),
        Some(_) => None,
    };
    require(class.is_some_and(|class| class != Class::Superseded), PageUnported)?;
    let (told, is_sound) = rows(&page, rules)?;
    require(told.is_empty() && is_sound, PageUnported)?;
    is_free(store, names, inputs, &path, &page.title)?;
    names.add(&path, &page.title);
    require(!names_itself(&page, rules, names.names())?, NameUnresolved)?;
    let named_before = named_before(None, &page, rules, names.names())?;
    // Python names a collection to the caller of such a page too, by an identity that the page does not have.
    let basis = unclaimed(store, &page, rules)?;
    let kind = if has_type { Kind::Structural } else { Kind::Unread };
    Ok(taken.drafted(reading, kind, named_before, basis))
}

/// Refuses a page without a compiled type in which Python finds a fault or a unit (`page::check`, for such a page).
fn check_plain(page: &Page, rules: &Rules) -> Result<(), Refusal> {
    let place = page.place;
    let is_file = place.tier == READ_WRITE && place.lane.is_none() && !place.structured && page.skill.is_none();
    require(is_file && place.plain && place.admitted && !place.routed, PageUnported)?;
    // An answer names a fault of the registry on such a page too.
    require(rules.registry_findings.is_empty(), PageUnported)?;
    let reading = page.reading;
    require(!rules.foreign_fields.iter().any(|field| reading.fields.has(field)), PageUnported)?;
    let found = &reading.semantics.as_ref().ok_or_else(|| back(PageUnported))?.units;
    let opens = |heading: &Heading| page.inputs.headings.opens_unit(&heading.title);
    require(units(page)?.is_empty() && !found.headings.iter().any(opens), PageUnported)?;
    let mut fence = Fence::default();
    let body = lines(&reading.body);
    require(body.iter().all(|line| fence.covers(line.body) || reads_whole(line.text(), page.inputs)), PageUnported)
}

/// What the answer rests on in saying of no collection that the page belongs there (`Routing::advice`). Python names a
/// collection to the caller of a page without an identity too, and that page goes back.
fn unclaimed(store: &Connection, page: &Page, rules: &Rules) -> Result<Basis, Refusal> {
    let (title, tags) = (page.title_as_written(), strings(page.field("tags"))?);
    let written = [title.as_str()].into_iter().chain(tags.iter().map(String::as_str));
    let stated = [
        ("type", strings(page.field("type"))?),
        ("category", strings(page.field("category"))?),
        ("project", page.projects()?.into_iter().collect()),
        ("tags", tags.clone()),
    ];
    let (found, basis) = rules.routing.find(store, written, stated)?;
    require(found.is_none(), PageUnported)?;
    Ok(basis)
}

impl Compiled {
    /// The receipt that the creation leaves, without the digest that only the turn knows.
    pub fn receipt(&self, path: &str, at: &str) -> Map<String, Value> {
        let receipt = json!({
            "schema_version": RECEIPT_VERSION, "kind": "qualifying", "operation": OPERATION, "reason": null,
            "page_identity": self.side.id, "page_path_at_review": path, "content_fingerprint": self.fingerprint,
            "draft_hash": self.sealed, "draft_token_hash": hex_digest(self.token.as_bytes()),
            "predecessor_content_hash": null, "predecessor_path": null, "provenance_server_at": at,
        });
        match receipt {
            Value::Object(receipt) => receipt,
            _ => unreachable!("the literal is an object"),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn read(arguments: Value) -> Option<(String, String, Option<(String, String)>)> {
        Arguments::of(&json!({"operation": ASKED, "arguments": arguments})).ok()
    }

    /// Catches an argument that the engine leaves out of the save without a word.
    #[test]
    fn a_call_with_anything_else_goes_back() {
        let made = read(json!({"path": "Quay.md", "content": "Oar"})).unwrap();
        assert_eq!(made, ("Quay.md".into(), "Oar".into(), None));
        assert_eq!(read(json!({"path": "Quay.md"})).unwrap().1, "", "the public tool leaves an empty text out");
        for more in [
            "allow_curated", "draft_hash", "draft_id", "draft_token", "file_kind", "overwrite", "relation_disposition",
            "relation_review_hash", "relation_review_reason", "semantic_transition_token", "validate_only",
        ] {
            let mut arguments = json!({"path": "Quay.md", "content": "Oar"});
            arguments[more] = Value::Null;
            assert!(read(arguments).is_none(), "{more}");
        }
        assert!(is_asked(&json!({"operation": ASKED})) && !is_asked(&json!({"operation": "files.append"})));
        assert!(!is_asked(&json!({})));
    }

    /// Two fields come in the order of their names, and a value of another kind has another spelling in the page.
    #[test]
    fn a_header_has_one_plain_field() {
        let field = |fields: Value| read(json!({"path": "Quay.md", "frontmatter": fields})).map(|made| made.2);
        assert_eq!(field(json!({"title": "Oar"})), Some(Some(("title".into(), "Oar".into()))));
        for other in [
            json!({}), json!({"title": "Oar", "shelf": "low"}), json!({"title": 3}), json!({"title": null}),
            json!({"title": ["Oar"]}), json!({"a b": "Oar"}), json!({"": "Oar"}), json!({"tïtle": "Oar"}), json!([]),
        ] {
            assert_eq!(field(other.clone()), None, "{other}");
        }
    }
}
