//! The one rule that switches the skills of a pack (`switch.apply`), and the page and the log line of each status that
//! it writes (`set_frontmatter_field.set_frontmatter_field`, for the status alone).
//!
//! No status stands here. The state names the one that switches a skill off, and whether a skill is off is what the
//! class of its status says (`skill::mode`).

use std::io::ErrorKind;

use rusqlite::{params, Connection, OptionalExtension};
use serde::Deserialize;

use super::record::text;
use super::written::Record;
use super::yaml_text::{frontmatter, holds};
use super::{read_file, Kept, Packs, UNPORTED};
use crate::derive::unicode::is_space;
use crate::derive::value::V;
use crate::derive::{page, parse};
use crate::edge::text::edited::{body, without};
use crate::edge::text::patched::{others, reads_alike, Value, UPDATED};
use crate::held::Root;
use crate::json::J;
use crate::note::links::repr;
use crate::save::Refusal;
use crate::sha256::hex_digest;
use crate::skill;
use crate::store::Control;
use crate::yaml::Y;

// The closed values of the record format (`record.py`, `format.py`), which the code of both sides implements.
const COLLECTION: &str = "collection";
const SKILL: &str = "skill";
const MAPPED: &str = "mapped";
/// How the log names a save of a field.
const LOGGED: &str = "set_frontmatter_field";
/// The most bytes of a page that this port reads. Python has no bound.
const MAX_PAGE_BYTES: u64 = 16 << 20;

/// `state.switch` of the frame (`save_state_packs.state`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// The fields of `record.PartRecord`.
    pub(super) part_fields: Vec<String>,
    /// The status that switches a skill off (`switch.off_status`), and the field that holds a page's status.
    off: String,
    field: String,
    /// The start of every path in the trash.
    trash: String,
    /// `skill_block.identify`.
    skills: skill::Rules,
    /// `collisions.live_skill_names`.
    names: Names,
}

/// How the catalogue is asked for the skills of one name (`context_catalogue.skills_named`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Names {
    /// The mark of a whole catalogue of this release.
    built: String,
    /// The most pages of one name that are told apart.
    limit: usize,
    /// The classes of a status that leave a skill on, and none for a skill that has no class.
    live: Vec<Option<String>>,
}

/// The page that stands at the path of a skill in the record.
pub enum Page {
    Text(String),
    /// No page of the vault has the skill's identity any more, so it was not moved either.
    Gone,
}

/// What the switch reads beside the files of the pack. Each of the two refuses what it cannot tell for sure.
pub struct Vault<'a> {
    /// The page at a path, which holds or held the skill with this identity.
    pub page: &'a dyn Fn(&str, &str) -> Result<Page, Refusal>,
    /// The paths of the skills that are on and have this name, from a catalogue that is complete.
    pub live: &'a dyn Fn(&str) -> Result<Vec<String>, Refusal>,
}

/// The vault as its store, its catalogue and its files show it at one moment.
///
/// Python reads each page from its file. So a page counts only where the file and the store hold the same bytes, and
/// nothing waits for it: every other page is Python's.
pub struct Shown<'a> {
    pub store: &'a Connection,
    /// None for a vault that has no catalogue yet.
    pub catalogue: Option<&'a Connection>,
    pub files: &'a Root,
    pub control: &'a Control,
}

impl Shown<'_> {
    /// `switch.find_skill`, for a page that did not move. The caller compares the identity of a page that is there.
    pub fn page(&self, path: &str, identity: &str) -> Result<Page, Refusal> {
        let waits = "SELECT 1 FROM store_held WHERE path = ?1 \
                     UNION ALL SELECT 1 FROM store_derivation_queue WHERE path = ?1 \
                     UNION ALL SELECT 1 FROM store_projection_queue WHERE path = ?1 OR from_path = ?1";
        require(!self.store.prepare(waits)?.exists([path])?)?;
        let body = "SELECT body FROM store_pages WHERE path = ?1";
        let body: Option<Vec<u8>> = self.store.query_row(body, [path], |row| row.get(0)).optional()?;
        if let Some(body) = body {
            let mut go_on = || self.control.stop_reason().map_or(Ok(()), Err);
            require(read_file(self.files, path, MAX_PAGE_BYTES, &mut go_on)? == body)?;
            return Ok(Page::Text(String::from_utf8(body).map_err(|_| UNPORTED)?));
        }
        require(self.files.look(path).is_err_and(|error| error.kind() == ErrorKind::NotFound))?;
        // A page that waits for its rows may have the identity too: its claim says so, and none says that nobody looked.
        let owned = "SELECT 1 FROM identities WHERE status = 'valid' AND exomem_id = ?1 \
                     UNION ALL SELECT 1 FROM store_derivation_queue WHERE claim = ?1 OR claim IS NULL";
        require(!self.store.prepare(owned)?.exists([identity])?)?;
        Ok(Page::Gone)
    }

    /// `collisions.live_skill_names` for one name, from a catalogue that has seen every page.
    pub fn live(&self, rules: &Rules, name: &str) -> Result<Vec<String>, Refusal> {
        let catalogue = self.catalogue.ok_or(UNPORTED)?;
        let built = "SELECT 1 FROM catalogue_meta WHERE key = 'built' AND value = ?1";
        // An index without the class is that of an earlier release, which Python asks in another way.
        let indexed = "SELECT 1 FROM pragma_index_info('entries_skill') WHERE name = 'lifecycle_class'";
        require(catalogue.prepare(built)?.exists([&rules.names.built])? && catalogue.prepare(indexed)?.exists([])?)?;
        require(!catalogue.prepare("SELECT 1 FROM pending")?.exists([])?)?;
        let named = "SELECT path FROM entries INDEXED BY entries_skill \
                     WHERE skill != '' AND skill = ?1 AND lifecycle_class IS ?2 LIMIT ?3";
        let mut named = catalogue.prepare(named)?;
        let mut found = Vec::new();
        for class in &rules.names.live {
            let paths = named.query_map(params![name, class, rules.names.limit as i64 + 1], |row| row.get::<_, String>(0))?;
            found.extend(paths.collect::<Result<Vec<_>, _>>()?);
        }
        require(found.len() <= rules.names.limit)?;
        found.retain(|path| skill::is_file(path));
        Ok(found)
    }
}

/// One status that the switch writes. The page, its line in the log and the record are one commit.
#[derive(Debug, PartialEq)]
pub struct Switched {
    pub path: String,
    /// The hash of the page that this one replaces.
    pub before: String,
    pub page: String,
    /// What the log says of it, and how it names the save.
    pub logged: (&'static str, String),
    pub record: String,
}

/// What `switch.apply` returns.
#[derive(Default)]
pub struct Summary {
    pub is_on: bool,
    pub held: Vec<String>,
    pub written: Vec<J>,
    pub left_alone: Vec<J>,
    /// Whether a status that somebody set by hand leaves a skill on, and whether one leaves a skill off.
    pub on_by_hand: bool,
    pub off_by_hand: bool,
}

impl Summary {
    pub fn shown(&self) -> J {
        J::obj([
            ("on", J::Bool(self.is_on)),
            ("held", self.held()),
            ("written", J::Arr(self.written.clone())),
            ("left_alone", J::Arr(self.left_alone.clone())),
            // A catalogue that is not complete gives the call back.
            ("name_check_complete", J::Bool(true)),
        ])
    }

    pub fn held(&self) -> J {
        J::Arr(self.held.iter().map(J::str).collect())
    }

    /// `switch.exceptions`.
    pub fn exceptions(&self) -> String {
        let told = |item: &J| Some(format!(" {}: {}.", text(item, "path")?, text(item, "note")?));
        self.left_alone.iter().filter_map(told).collect()
    }
}

/// A skill whose page still has the status that a pack wrote last, and gets another one.
struct Pending {
    at: usize,
    id: String,
    path: String,
    page: String,
    wanted: Option<String>,
}

/// `switch.apply`: change `record` as Python does, and give each page that it writes in the order of the parts. `kept` is
/// the pack of a call that switches on. A call that switches off reads none.
///
/// `at` is the time of the pages, and `why` the reason that the log gives.
pub fn apply(
    packs: &Packs, rules: &Rules, vault: &Vault, record: &mut Record, kept: Option<&Kept>, at: &str, why: &str,
) -> Result<(Summary, Vec<Switched>), Refusal> {
    let mut summary = Summary { held: kept.map_or(Ok(Vec::new()), |_| holds_of(record))?, ..Summary::default() };
    summary.is_on = kept.is_some() && summary.held.is_empty();
    let parts = record.parts().to_vec();
    let (mut pending, mut restoring) = (Vec::new(), Vec::<(String, String)>::new());
    for (at, (_, part)) in parts.iter().enumerate() {
        if text(part, "kind") != Some(SKILL) || !in_pack(part)? || part.get("target") == Some(&J::Null) {
            continue;
        }
        let (id, path) = (named(part, "id")?, named(part, "target")?);
        let about = |status: Option<Option<&str>>, more: Vec<(&'static str, J)>| {
            let head = [("part", J::str(id)), ("path", J::str(path))].into_iter();
            J::obj(head.chain(status.map(|status| ("status", shown(status)))).chain(more))
        };
        if text(part, "disposition") == Some(MAPPED) {
            let note = "you manage this mapped skill separately and it may still be on";
            summary.left_alone.push(about(None, vec![("cause", J::str("mapped")), ("note", J::str(note))]));
            continue;
        }
        // Python looks for a page that moved. Without a recorded identity it could not know one.
        let identity = named(part, "skill_identity")?;
        require(skill::is_file(path) && !path.starts_with(&rules.trash))?;
        let page = match (vault.page)(path, identity)? {
            Page::Text(page) => page,
            Page::Gone => {
                let note = "the installed skill no longer has a live skill page";
                summary.left_alone.push(about(Some(None), vec![("note", J::str(note)), ("cause", J::str("missing_page"))]));
                continue;
            }
        };
        let front = front(packs, &page)?;
        require(is_identity(&page, identity)?)?;
        let wanted = if summary.is_on { status_of(part, "declared_status")? } else { Some(rules.off.as_str()) };
        let written = status_of(part, "written_status")?;
        let current = match front.get(&rules.field) {
            Some(Y::Str(status)) if !status.trim_matches(is_space).is_empty() => Some(status.as_str()),
            _ => None,
        };
        let hash = hex_digest(page.as_bytes());
        // A switch that ended between the record and the page.
        let is_interrupted = text(part, "switch_before_hash") == Some(hash.as_str());
        if current == wanted && (current == written || is_interrupted) {
            record.set_part(at, "written_status", shown(current));
            record.set_part(at, "switch_before_hash", J::Null);
        } else if current == written || is_interrupted {
            if summary.is_on {
                let front = with(&front, &rules.field, wanted);
                let is_live = skill::mode(&rules.skills, &front)? != skill::Mode::Disabled;
                restoring.extend(skill::name(&front)?.filter(|_| is_live).map(|name| (name, path.to_owned())));
            }
            let (id, path, wanted) = (id.to_owned(), path.to_owned(), wanted.map(str::to_owned));
            pending.push(Pending { at, id, path, page, wanted });
        } else {
            record.set_part(at, "switch_before_hash", J::Null);
            // A page that is no skill serves nothing, so nothing of it is on.
            let is_off = skill::name(&front)?.is_none() || skill::mode(&rules.skills, &front)? == skill::Mode::Disabled;
            let note = format!("the status was set by hand and the skill stays {}", if is_off { "off" } else { "on" });
            let more = vec![("off", J::Bool(is_off)), ("note", J::Str(note)), ("cause", J::str("set_by_hand"))];
            summary.left_alone.push(about(Some(current), more));
            summary.off_by_hand |= is_off;
            summary.on_by_hand |= !is_off;
        }
    }
    for (name, path) in &restoring {
        let is_taken = restoring.iter().any(|(other, at)| other == name && at != path)
            || (vault.live)(name)?.iter().any(|other| other != path);
        require(!is_taken)?; // Python words the refusal
    }
    let mut switched = Vec::new();
    for Pending { at: place, id, path, page, wanted } in pending {
        let wanted = wanted.as_deref();
        // The pack's own file may hold the field without a value.
        let is_dropped = wanted.is_none() && kept.is_some_and(|kept| !kept.has_field(&id, &rules.field));
        require(wanted.is_some() || kept.is_some_and(|kept| kept.has(&id)))?;
        let (old, text) = edited(&page, &rules.field, wanted, is_dropped, at)?;
        let before = hex_digest(page.as_bytes());
        record.set_part(place, "written_status", shown(wanted));
        record.set_part(place, "switch_before_hash", J::str(&before));
        let said = |value: Option<&str>| value.map_or(Ok("None".to_owned()), repr);
        let told = format!(
            "{LOGGED} via evermatter. {why} Field: {}. Old: {}. New: {}.",
            repr(&rules.field)?,
            said(old.as_deref())?,
            said(wanted)?,
        );
        // The log would write a link in another way.
        require(!told.contains("[["))?;
        switched.push(Switched { path: path.clone(), before, page: text, logged: (LOGGED, told), record: record.render()? });
        record.set_part(place, "switch_before_hash", J::Null);
        summary.written.push(J::obj([("part", J::Str(id)), ("path", J::Str(path)), ("status", shown(wanted))]));
    }
    Ok((summary, switched))
}

/// `switch.refresh_holds` for a pack that maps no collection: the holds of the collections that it made stay.
fn holds_of(record: &Record) -> Result<Vec<String>, Refusal> {
    let mut held = Vec::new();
    for (_, part) in record.parts() {
        if text(part, "kind") != Some(COLLECTION) || !in_pack(part)? || part.get("target") == Some(&J::Null) {
            continue;
        }
        // Python compares a mapped collection with the pack again.
        require(text(part, "disposition") != Some(MAPPED))?;
        if part.get("held").is_some_and(super::truthy) {
            held.push(named(part, "id")?.to_owned());
        }
    }
    Ok(held)
}

fn require(rule: bool) -> Result<(), Refusal> {
    Ok(holds(rule)?)
}

fn in_pack(part: &J) -> Result<bool, Refusal> {
    if let Some(J::Bool(is)) = part.get("in_pack") { Ok(*is) } else { Err(UNPORTED.into()) }
}

fn named<'a>(part: &'a J, name: &str) -> Result<&'a str, Refusal> {
    Ok(text(part, name).filter(|text| !text.is_empty()).ok_or(UNPORTED)?)
}

/// A status in the record: a text or none.
fn status_of<'a>(part: &'a J, name: &str) -> Result<Option<&'a str>, Refusal> {
    match part.get(name) {
        Some(J::Null) => Ok(None),
        Some(J::Str(status)) => Ok(Some(status)),
        _ => Err(UNPORTED.into()),
    }
}

fn shown(status: Option<&str>) -> J {
    status.map_or(J::Null, J::str)
}

fn front(packs: &Packs, page: &str) -> Result<Y, Refusal> {
    let (front, ..) = frontmatter(page, packs.control)?;
    Ok(front)
}

/// Whether the page has this identity and no other one (`memory_refs.identity_from_markdown`).
fn is_identity(stored: &str, identity: &str) -> Result<bool, Refusal> {
    let read = parse::strict_fields(stored).map_err(|_| UNPORTED)?.ok_or(UNPORTED)?;
    Ok(page::identity(&read.0).map_err(|_| UNPORTED)?.id.as_deref() == Some(identity))
}

fn with(front: &Y, field: &str, value: Option<&str>) -> Y {
    let Y::Map(entries) = front else { return front.clone() };
    let mut entries: Vec<_> = entries.iter().filter(|(name, _)| name != field).cloned().collect();
    entries.push((field.to_owned(), value.map_or(Y::Null, |value| Y::Str(value.to_owned()))));
    Y::Map(entries)
}

/// The page with another status and with `at` in `updated`, below its other fields, and the status that it had. A status
/// that is dropped leaves no field behind; another one that is none leaves the field without a value.
///
/// A page whose header would then say anything else than before is Python's, as in `patched::patched`.
fn edited(
    stored: &str, field: &str, status: Option<&str>, is_dropped: bool, at: &str,
) -> Result<(Option<String>, String), Refusal> {
    let refused = || Refusal::from(UNPORTED);
    if stored.contains('\r') || !stored.starts_with("---\n") || !reads_alike(stored) {
        return Err(refused());
    }
    let (before, _) = parse::strict_fields(stored).map_err(|_| refused())?.ok_or_else(refused)?;
    let old = match before.get(field) {
        None | Some(V::Null) => None,
        Some(V::Str(old)) => Some(old.clone()),
        Some(_) => return Err(refused()),
    };
    let header = parse::split(stored).header.ok_or_else(refused)?;
    let mut header = without(header, &format!("{field}:"));
    if !is_dropped {
        let line = match status {
            Some(status) => Value::Text(status.to_owned()).line(field).ok_or_else(refused)?,
            None => format!("{field}:"),
        };
        header = format!("{}\n{line}", header.trim_end_matches(is_space));
    }
    let header = without(&header, &format!("{UPDATED}:"));
    let page = format!("---\n{}\n{UPDATED}: {at}\n---\n{}", header.trim_end_matches(is_space), body(stored));

    let (after, _) = parse::strict_fields(&page).map_err(|_| refused())?.ok_or_else(refused)?;
    let is_set = match (after.get(field), status) {
        (None, None) => is_dropped,
        (Some(V::Null), None) => !is_dropped,
        (Some(V::Str(now)), Some(status)) => now == status,
        _ => false,
    };
    if is_set && after.has(UPDATED) && others(&before, field) == others(&after, field) { Ok((old, page)) } else { Err(refused()) }
}
