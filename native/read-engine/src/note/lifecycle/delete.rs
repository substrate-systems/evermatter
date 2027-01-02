//! What a delete of a page stores and answers (`delete_file._delete_file_local`, `_trash_in_store`): the page stands in the
//! bin with its bytes, beside a file that says where it came from.

use std::collections::BTreeSet;

use rusqlite::Connection;
use serde::Deserialize;

use super::super::append::page as stored_at;
use super::super::links::repr;
use super::super::names::settled;
use super::super::page::{read_text, stored};
use super::super::terminal::{none, object, texts};
use super::super::{back, require};
use super::{arguments, is_ordinary, logged, moving, page, report, unheld, vault, Stated};
use crate::derive::inputs::Layout;
use crate::derive::pyjson::{dumps, DEFAULT};
use crate::derive::resolve::name_key;
use crate::derive::unicode::{nfkc, strip};
use crate::derive::value::V;
use crate::edge::text::relocated::Relocated;
use crate::json::{float_repr, J};
use crate::model::PageRef;
use crate::protocol::Reason::{ArgsUnported, NameUnresolved, PageUnported, VaultLayout};
use crate::save::bin::{SideFile, Way};
use crate::save::moved::linked;
use crate::save::plan::{Base, Plan, Write};
use crate::save::terminal::committed;
use crate::save::{Refusal, Request};

/// How the log names the save.
const LOGGED: &str = "delete_file (trash)";
/// Who the side file says has deleted the page.
const DELETED_BY: &str = "evermatter";
/// The most entries of one name and one second that are looked at.
const MAX_ENTRIES: usize = 99;

/// The call, without a field that asks for a folder or for a tree that another tool edits.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Arguments {
    path: String,
    #[serde(default)]
    confirm: bool,
    #[serde(default)]
    force_orphan: bool,
    #[serde(default)]
    force_superseded: bool,
    expected_dead_inbound: Option<Vec<String>>,
}

impl Arguments {
    /// The pages whose links the caller expects to break, by the paths that Python makes of them.
    fn expected(&self, layout: &Layout) -> BTreeSet<String> {
        let named = |written: &String| {
            let path = strip(written).replace('\\', "/");
            let path = path.trim_start_matches('/');
            let path = if path.ends_with(".md") { path.to_owned() } else { format!("{path}.md") };
            if layout.is_full_path(&path) { path } else { layout.join(&path) }
        };
        self.expected_dead_inbound.iter().flatten().map(named).collect()
    }
}

/// What Python found for this call.
#[derive(Deserialize)]
struct Asked {
    /// The page, by the path that Python resolved.
    path: String,
    /// The text that Python judged, by its hash.
    sha256: String,
    links: Vec<Link>,
    /// Every page that the rows name as linking to it.
    linked_from: BTreeSet<String>,
    /// Each file on the disk at one of the places that the page may take in the bin.
    taken: BTreeSet<String>,
    /// The bytes that wait beside the place. None where Python refuses the call as it stands.
    placed: Option<Placed>,
    /// What the answer says first of the stored links that end at the page (`delete_file._stored_links_before_delete`): JSON
    /// in a text, because a state keeps no order of its keys.
    stored_links: String,
}

/// One link to the page (`vault.InboundLink`).
#[derive(Deserialize)]
struct Link {
    path: String,
    line_number: i64,
    context: String,
    raw_target: String,
    /// What the store holds of the page that links, or None for a file that it does not hold.
    base: Option<(i64, String)>,
}

impl Link {
    fn said(&self) -> J {
        object(vec![
            ("path", J::str(&self.path)),
            ("line_number", J::Int(self.line_number)),
            ("context", J::str(&self.context)),
            ("raw_target", J::str(&self.raw_target)),
        ])
    }
}

#[derive(Deserialize)]
struct Placed {
    temporary: String,
    destination: String,
    text: String,
}

impl Placed {
    fn destination(&self, path: &str, suffix: &str) -> Result<PageRef, Refusal> {
        // Python will rename the temporary to the original destination even if a new plan picks another bin slot.
        if self.destination != format!("{path}{suffix}") {
            return Err(Refusal::SideFile);
        }
        page(&self.destination)
    }
}

pub fn plan(request: &Request, store: &Connection) -> Result<Plan, Refusal> {
    let vault = vault(request, store)?;
    let (inputs, rules, given) = (&*vault.inputs, &vault.rules, &request.given);
    let call: Arguments = arguments(&request.args)?;
    require(call.confirm, ArgsUnported)?;
    settled(store, inputs, rules)?;
    let path = stored_at(store, inputs, rules, &call.path)?;
    let stated: Stated<Asked> = request.stated("lifecycle")?;
    require(!path.starts_with(&stated.folder), PageUnported)?;
    unheld(store, &path)?;
    is_ordinary(&vault, store, &path, &stated.tier)?;
    let asked = stated.asked.as_ref().ok_or_else(|| back(PageUnported))?;
    require(asked.path == path, NameUnresolved)?;
    let held = stored(store, &path)?.ok_or_else(|| back(NameUnresolved))?;
    if held.base.sha256 != asked.sha256 {
        return Err(Refusal::Conflict);
    }

    let reading = read_text(held.text.clone(), inputs.place(store, &path)?, inputs)?;
    let fields = &reading.fields;
    let successor = fields.get("superseded_by").is_some_and(V::truthy);
    require(!successor || call.force_superseded, ArgsUnported)?;
    // Python warns of an active one, and the engine moves no page of the folder of Entities anyway.
    let is_entity = matches!(fields.get("type"), Some(V::Str(name)) if inputs.note_types.is_entity(name));
    require(!is_entity, PageUnported)?;

    let expected = call.expected(&inputs.layout);
    let (ignored, left): (Vec<&Link>, Vec<&Link>) = asked.links.iter().partition(|link| expected.contains(&link.path));
    require(left.is_empty() || call.force_orphan, ArgsUnported)?;
    let mut warnings = Vec::new();
    if !left.is_empty() {
        warnings.push(format!(
            "force_orphan=true: trashed with {} inbound link(s) still pointing here. Run `audit` to surface the new \
             broken links.",
            left.len()
        ));
    }

    let to = place(store, &stated, &asked.taken, inputs.layout.relative(&path))?;
    let placed = asked.placed.as_ref().ok_or_else(|| back(PageUnported))?;
    let said = |links: &mut dyn Iterator<Item = &Link>| J::Arr(links.map(Link::said).collect());
    let text = indented(&object(vec![
        ("original_path", J::str(&path)),
        ("trashed_at", J::str(&stated.now)),
        ("deleted_by", J::str(DELETED_BY)),
        ("inbound_link_count_at_trash", J::Int(asked.links.len() as i64)),
        ("inbound_ignored_at_trash", said(&mut ignored.iter().copied())),
        ("inbound_remaining_at_trash", said(&mut left.iter().copied())),
        ("force_orphan_used", J::Bool(call.force_orphan && !left.is_empty())),
        ("force_superseded_used", J::Bool(call.force_superseded && successor)),
        ("allow_curated_used", J::Bool(false)),
        ("frontmatter_snapshot", safe(fields)?),
    ]));
    // The bytes that wait are the ones that the commit records, so they must be of this very state.
    if text != placed.text {
        return Err(Refusal::SideFile);
    }

    let mut told = format!(
        "Trashed {} \u{2192} {} via evermatter Tier 2. inbound_links_at_trash={} (ignored={}, remaining={}).",
        repr(&path)?, repr(&to)?, asked.links.len(), ignored.len(), left.len()
    );
    for (is_given, name) in [(call.force_orphan, "force_orphan"), (call.force_superseded, "force_superseded")] {
        if is_given {
            told.push_str(&format!(" {name}=true."));
        }
    }
    let day = stated.now.get(..10).ok_or_else(|| back(VaultLayout))?;
    let side = SideFile {
        bin: stated.bin(),
        page: placed.destination(&to, &stated.suffix)?,
        text,
        claims: stated.claims.clone(),
        way: Way::Placed { temporary: page(&placed.temporary)? },
    };
    let beside = side.page.as_str().to_owned();
    let writes = vec![
        logged(&vault, store, day, LOGGED, &path, &told)?,
        Write::Moved {
            from: page(&path)?,
            base: held.base,
            to: page(&to)?,
            linked_from: Some(asked.linked_from.iter().map(|path| page(path)).collect::<Result<_, Refusal>>()?),
            text: Relocated::default(),
            side: Some(side),
        },
    ];
    // The side file repeats a line of each page that links, so each must still have it.
    let mut reads = Vec::new();
    let mut seen = BTreeSet::from([path.as_str(), rules.log.as_str()]);
    for link in &asked.links {
        if let (true, Some((revision, sha256))) = (seen.insert(&link.path), &link.base) {
            // One of them has changed since Python read its links, so Python asks for them anew.
            let stands = stored(store, &link.path)?.is_some_and(|now| now.base.sha256 == *sha256);
            if !stands {
                return Err(Refusal::Dependents);
            }
            reads.push((page(&link.path)?, Base { revision: *revision, sha256: sha256.clone() }));
        }
    }

    let Ok(J::Obj(mut leaf)) = serde_json::from_str(&asked.stored_links) else { return Err(back(PageUnported)) };
    let said = [
        ("path", J::str(&path)),
        ("trash_path", J::str(&to)),
        ("trash_meta_path", J::str(&beside)),
        ("inbound_link_count", J::Int(left.len() as i64)),
        ("inbound_ignored_count", J::Int(ignored.len() as i64)),
        ("warnings", if warnings.is_empty() { none() } else { texts(&warnings) }),
        ("index", report("delete", &path)),
    ];
    leaf.extend(said.map(|(name, value)| (name.to_owned(), value)));
    let answer = committed(given, ("path", J::str(&path)), warnings.len(), J::Obj(leaf), &[]);
    let plan = moving(
        &vault, writes, reads, Some(path.clone()), J::obj([("binned", J::str(&path)), ("beside", J::str(&beside))]), answer,
    );
    // A page that began to link to this one since Python looked. The commit asks it again.
    linked(store, &plan, Some(&inputs.layout))
        .map_err(|refusal| if refusal == Refusal::Conflict { Refusal::Dependents } else { refusal })?;
    Ok(plan)
}

/// Where the page goes in the bin (`planned_trash_path`, `free_trash_path`): a folder for the day, and a name with the
/// time and with the page's own path. A place that a page, a side file or any file on the disk has already gives the next
/// number.
fn place(
    store: &Connection, stated: &Stated<Asked>, taken: &BTreeSet<String>, below: &str,
) -> Result<String, Refusal> {
    let name = below.replace('/', "__");
    require(nfkc(&name) == name, NameUnresolved)?;
    let (day, time) = stated.now.split_once('T').ok_or_else(|| back(VaultLayout))?;
    let time = time.get(..8).ok_or_else(|| back(VaultLayout))?.replace(':', "");
    let stem = format!("{}{day}/{time}-{}", stated.folder, name.strip_suffix(".md").unwrap_or(&name));
    let holds = "SELECT 1 FROM store_path_keys WHERE path_key = ?1 OR (path_key >= ?1 || '/' AND path_key < ?1 || '0')";
    let mut holds = store.prepare(holds)?;
    for number in 1..=MAX_ENTRIES {
        let place = if number == 1 { format!("{stem}.md") } else { format!("{stem}-{number}.md") };
        let mut is_free = true;
        for slot in [place.clone(), format!("{place}{}", stated.suffix), format!("{}{}", place.strip_suffix(".md").unwrap_or(&place), stated.companion)] {
            is_free &= !taken.contains(&slot) && !holds.exists([name_key(&slot)])?;
        }
        if is_free {
            return Ok(place);
        }
    }
    Err(back(PageUnported))
}

/// `delete_file._make_json_safe` of a header. A value that JSON has no form for gives the call back.
fn safe(value: &V) -> Result<J, Refusal> {
    Ok(match value {
        V::Null => J::Null,
        V::Bool(value) => J::Bool(*value),
        V::Int(value) => J::Int(*value),
        V::Float(value) => J::Float(*value),
        V::Str(text) => J::str(text),
        V::Date(date) => J::Str(date.iso()),
        V::DateTime(time) => J::Str(time.iso('T')),
        V::Seq(items) => J::Arr(items.iter().map(safe).collect::<Result<_, _>>()?),
        V::Map(entries) => {
            let mut fields: Vec<(String, J)> = Vec::with_capacity(entries.len());
            for (key, value) in entries {
                let key = match key {
                    V::Null => "None".to_owned(),
                    V::Bool(true) => "True".to_owned(),
                    V::Bool(false) => "False".to_owned(),
                    V::Int(value) => value.to_string(),
                    V::Float(value) => float_repr(*value),
                    V::Str(text) => text.clone(),
                    V::Date(date) => date.iso(),
                    V::DateTime(time) => time.iso('T'),
                    V::Seq(_) | V::Map(_) => return Err(back(PageUnported)),
                };
                // Two keys that read the same are one in Python's answer, at the place of the first.
                require(fields.iter().all(|(name, _)| *name != key), PageUnported)?;
                fields.push((key, safe(value)?));
            }
            J::Obj(fields)
        }
    })
}

/// `json.dumps(value, indent=2)`.
fn indented(value: &J) -> String {
    fn write(value: &J, depth: usize, out: &mut String) {
        let line = |out: &mut String, depth: usize| {
            out.push('\n');
            out.push_str(&"  ".repeat(depth));
        };
        match value {
            J::Arr(items) if !items.is_empty() => {
                out.push('[');
                for (at, item) in items.iter().enumerate() {
                    out.push_str(if at > 0 { "," } else { "" });
                    line(out, depth + 1);
                    write(item, depth + 1, out);
                }
                line(out, depth);
                out.push(']');
            }
            J::Obj(fields) if !fields.is_empty() => {
                out.push('{');
                for (at, (name, item)) in fields.iter().enumerate() {
                    out.push_str(if at > 0 { "," } else { "" });
                    line(out, depth + 1);
                    out.push_str(&dumps(&J::str(name), DEFAULT));
                    out.push_str(": ");
                    write(item, depth + 1, out);
                }
                line(out, depth);
                out.push('}');
            }
            other => out.push_str(&dumps(other, DEFAULT)),
        }
    }
    let mut out = String::new();
    write(value, 0, &mut out);
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::derive::parse;

    fn stated(now: &str) -> Stated<Asked> {
        Stated {
            folder: "_trash/".to_owned(),
            suffix: ".meta.json".to_owned(),
            companion: "-notes.md".to_owned(),
            claims: String::new(),
            is_vault_wide: false,
            tier: String::new(),
            now: now.to_owned(),
            asked: None,
        }
    }

    fn store(paths: &[&str]) -> Connection {
        let store = Connection::open_in_memory().unwrap();
        store.execute_batch("CREATE TABLE store_path_keys(path TEXT, path_key TEXT)").unwrap();
        for path in paths {
            store.execute("INSERT INTO store_path_keys VALUES (?1, ?2)", [*path, &name_key(path)]).unwrap();
        }
        store
    }

    #[test]
    fn a_place_in_the_bin_that_anything_holds_gives_the_next_number() {
        let first = "_trash/2026-01-02/030405-Shed__Oar list.md";
        let second = "_trash/2026-01-02/030405-Shed__Oar list-2.md";
        let stated = stated("2026-01-02T03:04:05.000123");
        let goes = |held: &[&str], taken: &[&str]| {
            let taken = taken.iter().map(|path| (*path).to_owned()).collect();
            place(&store(held), &stated, &taken, "Shed/Oar list.md").ok()
        };
        assert_eq!(goes(&[], &[]).as_deref(), Some(first));
        for held in [
            first,
            "_trash/2026-01-02/030405-SHED__oar list.md",
            "_trash/2026-01-02/030405-Shed__Oar list.md.meta.json",
            "_trash/2026-01-02/030405-Shed__Oar list-notes.md",
            "_trash/2026-01-02/030405-Shed__Oar list.md/Peg.md",
        ] {
            assert_eq!(goes(&[held], &[]).as_deref(), Some(second), "{held}");
        }
        // A file that the store does not know holds its place too.
        assert_eq!(goes(&[], &[first]).as_deref(), Some(second));
        assert_eq!(goes(&[first], &[second]).as_deref(), Some("_trash/2026-01-02/030405-Shed__Oar list-3.md"));
    }

    #[test]
    fn a_name_that_folds_to_another_one_goes_back() {
        assert!(place(&store(&[]), &stated("2026-01-02T03:04:05"), &BTreeSet::new(), "Shed/O\u{ff41}r.md").is_err());
    }

    #[test]
    fn a_side_file_prepared_for_one_slot_cannot_commit_to_another() {
        let stated = stated("2026-01-02T03:04:05");
        let empty = BTreeSet::new();
        let below = "Shed/Oar list.md";
        let first = place(&store(&[]), &stated, &empty, below).unwrap();
        let destination = format!("{first}{}", stated.suffix);
        let placed = Placed { temporary: String::new(), destination: destination.clone(), text: String::new() };
        assert_eq!(placed.destination(&first, &stated.suffix).unwrap().as_str(), destination);
        let next = place(&store(&[&first]), &stated, &empty, below).unwrap();
        assert!(matches!(placed.destination(&next, &stated.suffix), Err(Refusal::SideFile)));
    }

    #[test]
    fn the_side_file_has_the_form_of_pythons_json() {
        let header = "---\nseen: 2026-01-02\nat: 2026-01-02 03:04:05\ntags: [oar, \"\u{f6}\"]\nnone:\nbox: {a: 1, b: [], c: {}}\n---\n";
        let fields = parse::lenient_fields(header).unwrap();
        assert_eq!(
            indented(&safe(&fields).unwrap()),
            "{\n  \"seen\": \"2026-01-02\",\n  \"at\": \"2026-01-02T03:04:05\",\n  \"tags\": [\n    \"oar\",\n    \"\\u00f6\"\n  ],\n  \
             \"none\": null,\n  \"box\": {\n    \"a\": 1,\n    \"b\": [],\n    \"c\": {}\n  }\n}"
        );
        assert_eq!(indented(&J::Arr(Vec::new())), "[]");
        // Python writes the key 1 and the key "1" as one.
        let twice = V::Map(vec![(V::Int(1), V::Null), (V::str("1"), V::Null)]);
        assert!(safe(&twice).is_err());
    }
}
