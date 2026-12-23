//! A text that the caller wants kept as a file of its own, with a page beside it (`commands.op_preserve`).
//!
//! The file has the text's exact bytes. Whatever Python would change, refuse or find taken goes back to it.

use std::collections::{BTreeMap, BTreeSet};
use std::ffi::CString;
use std::io::ErrorKind;
use std::os::unix::ffi::OsStrExt;
use std::path::{Path, PathBuf};
use std::sync::Arc;

use rusqlite::{Connection, OpenFlags, OptionalExtension};
use serde::Deserialize;
use serde_json::Value;

use super::rules::Rules;
use super::{evidence_page, keeps_links, listed, listing, named_page, ACTIVITY, SOURCES};
use crate::derive::carriers;
use crate::derive::inputs::Inputs;
use crate::derive::page::MEMORY;
use crate::derive::temporal::DateTime;
use crate::derive::unicode::{casefold, class, is_alnum, lower, nfc, strip, Class};
use crate::edge::text::evidence::{original, Sidecar};
use crate::edge::text::{shared, SharedEdit};
use crate::json::J;
use crate::note::page::stored;
use crate::note::routing::Routing;
use crate::note::{back, require};
use crate::protocol::Reason::{
    ArgsUnported, DerivationBehind, Governance, PageUnported, StoreError, Surface, VaultLayout,
};
use crate::save::plan::{Bytes, Place, Plan, Write};
use crate::save::secrets::Secrets;
use crate::save::terminal::{committed, dashed};
use crate::save::{Refusal, Request};
use crate::sha256::hex_digest;

/// How the audit rows name the save.
const COMMAND: &str = "preserve_evidence";
/// The most bytes of a folder's or a file's name, and what the page's name adds to the file's.
const NAME: usize = 255;
const PAGE: &str = ".md";
/// What no name may hold (`preserve._INVALID_PATH_CHARS`), beside the control characters.
const INVALID: [char; 9] = ['<', '>', ':', '"', '/', '\\', '|', '?', '*'];
/// Free space that is left to the saves of others, which may take it between this look and the commit.
const SPARE: u64 = 64 << 20;

/// The public tool's arguments (`public_tools.SaveEvidence`). A field that this engine does not know gives the call back.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Wire {
    scope: String,
    category: String,
    name: String,
    text: String,
    description: Option<String>,
    title: Option<String>,
    domain: Option<String>,
    files: Option<Value>,
    upload: Option<Value>,
    sensitivity: Option<Value>,
    options: Option<Value>,
    /// How long the reply is. The door makes the reply from the stored terminal.
    #[serde(rename = "detail")]
    _detail: Option<Value>,
}

/// What Python states of the vault's originals (`evermatter.save_state_evidence`).
#[derive(Deserialize)]
struct Tree {
    /// Whether an original is a plain file here, and its page has no class of its own.
    is_sound: bool,
    vault: PathBuf,
    stage: PathBuf,
    /// The free space below which Python refuses an original, and the file that says how much of it uploads still take.
    floor: Option<u64>,
    credits: PathBuf,
    /// The folder of the originals, the name that a page gives it, and what it calls one of them.
    tree: String,
    tree_name: String,
    label: String,
    tag: String,
    /// The kind of source of a page that nobody gave one.
    kind: String,
    title_mark: (String, String),
    /// The endings that the engine takes, each with its media kind and its content type.
    endings: BTreeMap<String, (Option<String>, Option<String>)>,
    /// The keys that a page's topics may name as they stand.
    domains: BTreeSet<String>,
    /// The names that some systems keep for devices.
    devices: BTreeSet<String>,
    /// How the answer says that nobody gave the page a class, and who reads it. None where a policy says that.
    basis: String,
    disclosure: Option<Vec<(String, String)>>,
}

/// The part of the notes' rules that this save uses.
#[derive(Deserialize)]
struct Routed {
    routing: Routing,
}

pub fn evidence(request: &Request, store: &Connection) -> Result<Plan, Refusal> {
    // Another caller has a ceiling and an answer of its own.
    require(request.principal.unrestricted, Governance)?;
    let inputs = request.inputs()?;
    request.agrees(inputs.hold(store)?, "a page that the state was read from changed since")?;
    let (rules, tree): (Rules, Tree) = (request.stated("source")?, request.stated("evidence")?);
    request.agrees(tree.is_sound, "the vault does more with an original than keep it")?;
    let disclosure = tree.disclosure.as_ref().ok_or_else(|| back(Governance))?;
    require(stored(store, &rules.manifest)?.is_some(), VaultLayout)?;

    let given = &request.given;
    let wire = read(&request.args, &rules.secrets, &tree)?;
    let (media, content_type) = &tree.endings[&ending(&wire.name)];
    let description = wire.description.as_deref().map(strip).filter(|text| !text.is_empty());
    let title = evidence_page::title(wire.title.as_deref(), description)?;
    let folder = format!("{}/{}/{}", tree.tree, wire.scope, wire.category);
    let path = format!("{folder}/{}", wire.name);
    let page = format!("{path}{PAGE}");
    is_free(store, &tree, &wire, &path, &inputs)?;
    let (sha256, size) = (hex_digest(wire.text.as_bytes()), wire.text.len() as u64);
    is_new(store, &tree, &sha256)?;
    has_room(&tree, size)?;

    let family = [&wire.scope, &wire.category].map(|name| lower(name).replace(' ', "-"));
    let tags: Vec<String> = [tree.tag.clone()].into_iter().chain(family).collect();
    let routed = routed(request, store, &inputs, &tree, &wire.name, &tags, description)?;
    let id = dashed(given.ids().take()?)?;
    let now = DateTime { micros: 0, ..DateTime::at(given.at_ns) };
    let second = now.iso('T').replace("+00:00", "Z");
    let sidecar = Sidecar {
        id: (&rules.id_field, &id),
        title: title.as_deref(),
        title_mark: (&tree.title_mark.0, &tree.title_mark.1),
        label: &tree.label,
        kind: &tree.kind,
        captured: &second,
        topics: wire.domain.as_slice(),
        folders: [&tree.tree_name, &wire.scope, &wire.category],
        tags: &tags,
        description,
        name: &wire.name,
        path: &path,
        sha256: &sha256,
        size,
        media: media.as_deref(),
    };
    let mut writes =
        vec![Write::Create { page: named_page(&page)?, body: sidecar.page().ok_or_else(|| back(PageUnported))? }];
    writes.extend(activity(store, &inputs, &rules, &wire, &path, description, (&given.day, &second))?);
    // Python's batch keeps its pages first.
    writes.push(Write::Original {
        page: named_page(&path)?,
        place: Place { vault: tree.vault.clone(), stage: tree.stage.clone() },
        bytes: Bytes::Here(original(&wire.text)),
        sha256: sha256.clone(),
        size,
    });

    let text = |text: &str| J::str(text);
    let mut leaf = vec![
        ("path", text(&path)),
        ("stored_path", text(&path)),
        ("sidecar_path", text(&page)),
        ("ref", J::Str(format!("{MEMORY}{id}"))),
        ("state", text("stored")),
        ("outcome", text("stored")),
        ("warnings", J::Arr(Vec::new())),
        ("size", J::Int(size as i64)),
        ("hash", text(&sha256)),
        ("hash_algorithm", text("sha256")),
        ("media_id", J::Str(format!("sha256:{sha256}"))),
        ("content_type", content_type.as_deref().map_or(J::Null, J::str)),
        (
            "sensitivity",
            J::obj([
                ("classes", J::Arr(Vec::new())),
                ("basis", text(&tree.basis)),
                ("disclosure", J::obj(disclosure.iter().map(|(name, value)| (name.as_str(), text(value))))),
            ]),
        ),
    ];
    leaf.extend(routed.map(|route| ("records_routing", route)));
    let answer = committed(given, ("path", text(&path)), 0, J::obj(leaf), &[]);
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
        intents: Vec::new(),
        finish: Box::new(move |_| answer),
    })
}

/// The call, once Python would keep every word of it as it stands.
fn read(args: &Value, secrets: &Secrets, tree: &Tree) -> Result<Wire, Refusal> {
    let wire = Wire::deserialize(args).map_err(|_| back(ArgsUnported))?;
    let is_bare = [&wire.files, &wire.upload, &wire.sensitivity, &wire.options].iter().all(|field| field.is_none());
    require(is_bare && !wire.text.is_empty(), ArgsUnported)?;
    let is_kept = |name: &String| {
        let device = lower(name.split('.').next().unwrap_or_default());
        is_name(name) && !name.ends_with('.') && !tree.devices.contains(&device)
    };
    require([&wire.scope, &wire.category, &wire.name].into_iter().all(is_kept), ArgsUnported)?;
    let is_file = wire.name.len() + PAGE.len() <= NAME && tree.endings.contains_key(&ending(&wire.name));
    require(is_file && wire.domain.as_ref().is_none_or(|key| tree.domains.contains(key)), ArgsUnported)?;
    let said = [&wire.title, &wire.description];
    for text in said.into_iter().flatten() {
        // Python reads an origin comment as attribution, and links lead to pages that the answer would name.
        // A mark that parts lines for Python and not here would part the log's entry.
        let is_odd = |c: char| c.is_control() && c != '\n' && c != '\t' || matches!(c, '\u{2028}' | '\u{2029}');
        require(!text.contains(is_odd) && !text.contains("[[") && !carriers::may_carry(text), ArgsUnported)?;
    }
    let is_clean = |text: &String| !secrets.may_be_in(text);
    require(is_clean(&wire.text) && said.into_iter().flatten().all(is_clean), ArgsUnported)?;
    Ok(wire)
}

/// Whether `name` names a folder or a file as it stands, in a tree that is nobody else's. A mark at the start or an
/// escape may lead into a reserved one.
fn is_name(name: &str) -> bool {
    let is_plain = |c: char| {
        let is_seen = !c.is_control() && (c.is_ascii() || !matches!(class(c), Class::Unassigned) && !is_hidden(c));
        is_seen && !INVALID.contains(&c) && c != '%'
    };
    !name.is_empty()
        && name.len() <= NAME
        && strip(name) == name
        && !name.starts_with(['_', '.'])
        && !name.contains(".sync-conflict-")
        && !name.contains("[[")
        && name.chars().all(is_plain)
}

/// A character of a class outside letters, marks, numbers and symbols that may be a format or a private one. The common
/// punctuation of Unicode is none.
fn is_hidden(c: char) -> bool {
    let is_latin = matches!(c, '\u{a1}'..='\u{ac}' | '\u{ae}'..='\u{bf}');
    let is_general = matches!(c, '\u{2010}'..='\u{2027}' | '\u{2030}'..='\u{205e}');
    let is_wide = matches!(c, '\u{3001}'..='\u{3003}' | '\u{3008}'..='\u{3011}' | '\u{3014}'..='\u{301f}');
    let is_full_width = matches!(c, '\u{ff01}'..='\u{ff0f}');
    class(c) == Class::Other && !(is_latin || is_general || is_wide || is_full_width)
}

/// The ending of a file's name with its dot, in lower case. Empty where it has none.
fn ending(name: &str) -> String {
    name.rfind('.').filter(|at| *at > 0).map(|at| lower(&name[at..])).unwrap_or_default()
}

/// Refuses a save whose folders or file have another spelling here, and one whose names are taken.
fn is_free(store: &Connection, tree: &Tree, wire: &Wire, path: &str, inputs: &Inputs) -> Result<(), Refusal> {
    // A name without what parts its words: a folder that differs from another one only by that is taken for it.
    let words = |name: &str| spelled(name).chars().filter(|c| is_alnum(*c)).collect::<String>();
    let (above, own) = tree.tree.rsplit_once('/').unwrap_or(("", &tree.tree));
    let scope = format!("{}/{}", tree.tree, wire.scope);
    for (folder, name) in
        [(above, own), (tree.tree.as_str(), wire.scope.as_str()), (scope.as_str(), wire.category.as_str())]
    {
        let is_twin = |other: &String| other != name && words(other) == words(name);
        if beside(store, &tree.vault, folder)?.iter().any(is_twin) {
            return Err(Refusal::CaseTwin);
        }
    }
    let page = format!("{}{PAGE}", wire.name);
    for other in beside(store, &tree.vault, &format!("{scope}/{}", wire.category))? {
        require(other != wire.name && other != page, PageUnported)?;
        if [&wire.name, &page].iter().any(|name| spelled(name) == spelled(&other)) {
            return Err(Refusal::CaseTwin);
        }
    }
    require(!inputs.loose_files.contains(&format!("{path}{PAGE}")), PageUnported)?;
    // A page that moved keeps its old name, and that of its file.
    let bare = |path: &str| spelled(path.strip_suffix(PAGE).unwrap_or(path));
    let mut left = store.prepare("SELECT prior_path FROM prior_paths")?;
    for prior in left.query_map([], |row| row.get::<_, String>(0))? {
        require(bare(&prior?) != bare(path), PageUnported)?;
    }
    Ok(())
}

/// `vault_name_key`.
fn spelled(name: &str) -> String {
    casefold(&nfc(name))
}

/// The names in a folder, in the store and on the disk. A stored page may have no file yet, and a folder with only
/// other files has no page.
fn beside(store: &Connection, vault: &Path, folder: &str) -> Result<BTreeSet<String>, Refusal> {
    let below = if folder.is_empty() { String::new() } else { format!("{folder}/") };
    let mut found = BTreeSet::new();
    for table in ["store_pages", "store_binaries"] {
        let mut rows = store.prepare(&format!(
            "SELECT DISTINCT substr(path, length(?1) + 1, instr(substr(path, length(?1) + 1) || '/', '/') - 1) \
             FROM {table} WHERE ?1 = '' OR path > ?1 AND path < rtrim(?1, '/') || '0'"
        ))?;
        for name in rows.query_map([&below], |row| row.get(0))? {
            found.insert(name?);
        }
    }
    let listed = match std::fs::read_dir(vault.join(folder)) {
        Ok(listed) => listed,
        Err(error) if error.kind() == ErrorKind::NotFound => return Ok(found),
        Err(_) => return Err(back(PageUnported)), // no folder, or one that nobody can read
    };
    for entry in listed {
        let name = entry.map_err(|_| back(StoreError))?.file_name();
        found.insert(name.into_string().map_err(|_| back(PageUnported))?);
    }
    Ok(found)
}

/// Refuses bytes that a page or a file of the vault has already: Python then adds the family to that page, or finds that
/// the caller may not know of it.
fn is_new(store: &Connection, tree: &Tree, sha256: &str) -> Result<(), Refusal> {
    let is_there = |sql: &str, value: &str| store.query_row(sql, [value], |_| Ok(())).optional();
    let held = "SELECT 1 WHERE EXISTS (SELECT 1 FROM pages WHERE payload_hash = ?1) \
                OR EXISTS (SELECT 1 FROM store_binaries WHERE sha256 = ?1)";
    require(is_there(held, sha256)?.is_none(), ArgsUnported)?;
    // A page whose rows are still to come may have them.
    let owed = "SELECT 1 FROM store_derivation_queue WHERE path > ?1 || '/' AND path < ?1 || '0'";
    require(is_there(owed, &tree.tree)?.is_none(), DerivationBehind)
}

/// Refuses a file for which the volume may lack the room that Python leaves free (`media_capacity.upload_room`).
fn has_room(tree: &Tree, size: u64) -> Result<(), Refusal> {
    let Some(floor) = tree.floor else {
        return Ok(());
    };
    let path = CString::new(tree.vault.as_os_str().as_bytes()).map_err(|_| back(StoreError))?;
    // SAFETY: an all-zero `statvfs` is a valid value, and the call fills it from a path that lives through it.
    let mut volume: libc::statvfs = unsafe { std::mem::zeroed() };
    // SAFETY: as above.
    require(unsafe { libc::statvfs(path.as_ptr(), &mut volume) } == 0, StoreError)?;
    #[allow(clippy::unnecessary_cast)] // another system has other widths
    let free = (volume.f_bavail as u64).saturating_mul(volume.f_frsize as u64);
    let promised = if tree.credits.exists() {
        let credits = Connection::open_with_flags(&tree.credits, OpenFlags::SQLITE_OPEN_READ_ONLY)?;
        let sum = "SELECT (SELECT COALESCE(SUM(peak), 0) FROM credit_total) \
                   + (SELECT COALESCE(SUM(target_bytes), 0) FROM store_pages)";
        credits.query_row(sum, [], |row| row.get::<_, i64>(0))?.unsigned_abs()
    } else {
        0
    };
    let needed = [promised, size.saturating_mul(2), SPARE].iter().fold(floor, |sum, part| sum.saturating_add(*part));
    require(free >= needed, StoreError)
}

/// The collection of Records that the page belongs to in part (`semantic_writes._records_routing_from_terms`).
///
/// Python also keeps the page as an open question of a collection that it belongs to, so where one is weighed at all,
/// the save is Python's.
fn routed(
    request: &Request,
    store: &Connection,
    inputs: &Inputs,
    tree: &Tree,
    name: &str,
    tags: &[String],
    description: Option<&str>,
) -> Result<Option<J>, Refusal> {
    let mut routing = request.stated::<Routed>("note")?.routing;
    routing.words.unicode = Some(inputs.versions.unicode);
    request.agrees(routing.fits(store)?, "the store's collections are not the ones of the state")?;
    let title = format!("{}: {name}", tree.label);
    let written = [title.as_str()].into_iter().chain(tags.iter().map(String::as_str)).chain(description);
    let (found, basis) =
        routing.find(store, written, [("type", vec!["source".to_owned()]), ("tags", tags.to_vec())])?;
    require(found.is_none() && basis.is_empty(), Surface)?;
    Ok(None)
}

/// The lines of the vault's index and of the log. Python counts the listed pages with each save, and a count that is
/// behind is its own to put right.
fn activity(
    store: &Connection,
    inputs: &Inputs,
    rules: &Rules,
    wire: &Wire,
    path: &str,
    description: Option<&str>,
    (day, second): (&str, &str),
) -> Result<Vec<Write>, Refusal> {
    let Wire { scope, category, name, .. } = wire;
    for page in [&rules.sources_index, &rules.index, &rules.log] {
        keeps_links(store, inputs, rules.is_inside, page)?;
    }
    let read = |page| Ok::<_, Refusal>(stored(store, page)?.ok_or_else(|| back(VaultLayout))?.text);
    let counts = listing::sources(store, &rules.sources, &rules.on_disk, &inputs.loose_files)?;
    let (index, sources) = (read(&rules.index)?, read(&rules.sources_index)?);
    let is_same = |text: &str, edit| {
        Ok::<_, Refusal>(shared::apply(&[edit], text.as_bytes(), &mut None)?.bytes() == text.as_bytes())
    };
    let is_in_step = if counts.is_empty() {
        shared::value_of(&index, SOURCES).is_some_and(|at| &index[at] == "0") && !sources.contains("\n- ")
    } else {
        let (folders, counted) = listed(rules, &counts)?;
        is_same(&sources, folders)? && is_same(&index, counted)?
    };
    require(is_in_step && rules.listed.stands(store, &index)?, DerivationBehind)?;
    let line =
        format!("- {day} — `{}` (evidence, {scope}/{category}, mobile via evermatter)", inputs.layout.relative(path));
    let mut text = format!("> Mobile preserve via evermatter. scope={scope}, category={category}, filename={name}.");
    if let Some(description) = description {
        text.push_str(&format!(" Description: {}", evidence_page::logged(description)));
    }
    let top = SharedEdit::Recent { section: ACTIVITY.to_owned(), line };
    let log = SharedEdit::Log {
        heading: format!("## [{second}] preserve | {}", inputs.layout.relative(path)),
        text,
        names_trim: false,
    };
    [(&rules.index, top), (&rules.log, log)]
        .into_iter()
        .map(|(page, edit)| Ok(Write::Shared { page: named_page(page)?, edits: vec![edit] }))
        .collect()
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    fn tree(vault: &Path) -> Tree {
        serde_json::from_value(json!({
            "is_sound": true, "vault": vault, "stage": vault, "floor": null, "credits": vault.join("none"),
            "tree": "Kept", "tree_name": "Kept", "label": "Kept", "tag": "kept", "kind": "other",
            "title_mark": ["a", "b"], "endings": {".txt": ["text", "text/plain"]}, "domains": ["tides"],
            "devices": ["con"], "basis": "none", "disclosure": [],
        }))
        .unwrap()
    }

    fn asked(fields: Value) -> Result<Wire, Refusal> {
        let mut args =
            json!({"scope": "Harbor watch", "category": "Lamp logs", "name": "wicks.txt", "text": "Nine\r\n"});
        args.as_object_mut().unwrap().extend(fields.as_object().unwrap().clone());
        reads(&args)
    }

    fn reads(args: &Value) -> Result<Wire, Refusal> {
        read(args, &Default::default(), &tree(Path::new("/none")))
    }

    /// Python cleans, refuses or keeps these elsewhere. A core that saved one would leave a file that Python never makes.
    #[test]
    fn a_call_that_python_does_not_take_as_it_stands_goes_back() {
        for refused in [
            json!({"files": []}),
            json!({"upload": {}}),
            json!({"options": {}}),
            json!({"sensitivity": []}),
            json!({"unheard": 1}),
            json!({"text": ""}),
            json!({"domain": "Tides"}),
            json!({"description": "see [[Tide log]]"}),
            json!({"description": "one\rtwo"}),
            json!({"description": "one\u{2028}two"}),
            json!({"title": "one\u{0}"}),
        ] {
            assert!(asked(refused.clone()).is_err(), "{refused}");
        }
        for name in [
            "wicks",
            ".txt",
            "wicks.md",
            "wicks.csv",
            " wicks.txt",
            "wicks.txt ",
            "a/wicks.txt",
            "wicks?.txt",
            "a\u{7}.txt",
            "a\u{200b}.txt",
            "a\u{202e}.txt",
            "_wicks.txt",
            "wick%5F.txt",
            "a.sync-conflict-1.txt", "con.txt",
            "[[a]].txt",
        ] {
            assert!(asked(json!({"name": name})).is_err(), "{name:?}");
        }
        let long = format!("{}.txt", "w".repeat(249));
        assert!(asked(json!({"name": long})).is_err(), "the page's name would be too long");
        for folder in ["", ".", "..", "con", "Con.old", "Harbor.", "a/b", "_Schema", " harbor"] {
            assert!(asked(json!({"scope": folder})).is_err(), "{folder:?}");
            assert!(asked(json!({"category": folder})).is_err(), "{folder:?}");
        }
        for kept in
            [json!({"name": "Tide — 港口.TXT"}), json!({"domain": "tides"}), json!({"text": "\n", "detail": "full"})]
        {
            assert!(asked(kept.clone()).is_ok(), "{kept}");
        }
    }

    fn store(pages: &[&str], files: &[&str]) -> Connection {
        let store = Connection::open_in_memory().unwrap();
        let tables = "CREATE TABLE store_pages(path TEXT); CREATE TABLE store_binaries(path TEXT, sha256 TEXT);
                      CREATE TABLE pages(path TEXT, payload_hash TEXT); CREATE TABLE store_derivation_queue(path TEXT);";
        store.execute_batch(tables).unwrap();
        for page in pages {
            store.execute("INSERT INTO store_pages VALUES (?1)", [page]).unwrap();
        }
        for file in files {
            store.execute("INSERT INTO store_binaries VALUES (?1, 'digest of ' || ?1)", [file]).unwrap();
        }
        store
    }

    /// A folder that only the disk or only the store knows must be found, or a second spelling of it comes to be.
    #[test]
    fn the_names_beside_come_from_the_store_and_the_disk() {
        let disk = std::env::temp_dir().join(format!("evidence-names-{}", std::process::id()));
        std::fs::create_dir_all(disk.join("Kept/On disk")).unwrap();
        let store = store(&["Kept/Harbor/a.md", "Kept/b.md", "Keptsake/c.md", "Kept.md"], &["Kept/Files/d/e.txt"]);
        let names = |folder| beside(&store, &disk, folder).unwrap().into_iter().collect::<Vec<_>>();
        assert_eq!(names("Kept"), ["Files", "Harbor", "On disk", "b.md"]);
        assert_eq!(names("Kept/Files"), ["d"]);
        assert_eq!(names("Kept/None"), [""; 0]);
        assert_eq!(names(""), ["Kept", "Kept.md", "Keptsake"]);
        std::fs::remove_dir_all(&disk).unwrap();
    }

    /// Python adds the family to the page that has the bytes. A second copy would be one that no later reader can tell
    /// from the first.
    #[test]
    fn bytes_that_the_vault_holds_go_back() {
        let tree = tree(Path::new("/none"));
        let store = store(&[], &["Kept/a.txt"]);
        assert_eq!(is_new(&store, &tree, "digest of Kept/a.txt"), Err(back(ArgsUnported)));
        assert_eq!(is_new(&store, &tree, "other"), Ok(()));
        store.execute("INSERT INTO pages VALUES ('Kept/b.txt.md', 'page')", []).unwrap();
        assert_eq!(is_new(&store, &tree, "page"), Err(back(ArgsUnported)));
        store.execute("INSERT INTO store_derivation_queue VALUES ('Notes/c.md')", []).unwrap();
        assert_eq!(is_new(&store, &tree, "other"), Ok(()));
        store.execute("INSERT INTO store_derivation_queue VALUES ('Kept/c.txt.md')", []).unwrap();
        assert_eq!(is_new(&store, &tree, "other"), Err(back(DerivationBehind)));
    }

    #[test]
    fn a_volume_without_the_room_that_python_leaves_free_goes_back() {
        let mut tree = tree(&std::env::temp_dir());
        assert_eq!(has_room(&tree, u64::MAX), Ok(()), "a vault without a floor");
        tree.floor = Some(0);
        assert_eq!(has_room(&tree, u64::MAX), Err(back(StoreError)));
        tree.floor = Some(1 << 60);
        assert_eq!(has_room(&tree, 1), Err(back(StoreError)));
    }
}
