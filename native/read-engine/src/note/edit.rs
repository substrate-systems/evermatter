//! What an edit of a stored note stores and answers (`edit.edit`, `multi_edit.multi_edit`), for the edits of its text
//! and of its tags. The other edits go back to Python.

use std::collections::HashMap;

use rusqlite::{Connection, OptionalExtension};
use serde::Deserialize;
use serde_json::Value;

use super::args::{clean_tags, has_plain_lines, is_plain, reason, retires, Detail};
use super::edited::{live, replaced, sectioned, Position, View};
use super::existing::{Archive, Edit, Held, Sides};
use super::names::{id_at, settled, Resolver};
use super::page::{is_skill, own_type, Side};
use super::relations::Others;
use super::review::{self, Previewed};
use super::rules::Rules;
use super::stated::{gained_or_accepted, rows};
use super::terminal::{object, texts, Note};
use super::{back, clock, links, logged, require, tags, units, Vault};
use crate::derive::inputs::Inputs;
use crate::derive::resolve::{Found, Names};
use crate::derive::text::is_line_end;
use crate::derive::unicode::strip;
use crate::edge::text::edited::{self, edited, rendered};
use crate::json::J;
use crate::protocol::Reason::{ArgsUnported, PageUnported, VaultLayout};
use crate::read::is_short_id;
use crate::save::derived::EXCLUDED;
use crate::save::plan::Plan;
use crate::save::{Refusal, Request};

/// How the audit rows name the save, and how its history does.
const COMMAND: &str = "edit_memory";
const OPERATION: &str = "edit";
/// How the log names an edit of several places.
const BATCH: &str = "multi_edit";
/// What Python may add to the answer where the body of a note changes: the pages that say something close to it, which
/// it finds by their vectors after the commit (`edit.commit_edit`).
pub(super) const NEW_BODY: [&str; 1] = ["overlap"];
/// What the title of a page may not hold where a link shows it: a reader would take it for the link's own marks
/// (`vault._LINK_TITLE_REFUSED`).
const MARKS: [char; 8] = ['#', '|', '[', ']', '`', '\r', '\n', '/'];
/// How the folder of a source's parts ends, and the one of a video's frames (`extraction_parts.FOLDER_SUFFIX`,
/// `scene_frames.FRAMES_DIR_SUFFIX`).
const PARTS: &str = ".parts";
const FRAMES: &str = ".frames";

/// The public tool's arguments (`public_tools.EditNote`). A field that this engine does not know gives the call back.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Wire {
    note: String,
    why: String,
    action: Action,
    old_text: Option<String>,
    new_text: Option<String>,
    replace_all: Option<bool>,
    edits: Option<Vec<Pair>>,
    heading: Option<String>,
    position: Option<Position>,
    create_missing: Option<bool>,
    body: Option<String>,
    tags: Option<Vec<String>>,
    retire_units: Option<Vec<String>>,
    unlinked_reason: Option<String>,
    review: Option<String>,
    preview: Option<bool>,
    /// How long the reply is. The door makes the reply from the stored terminal.
    #[serde(rename = "detail")]
    _detail: Option<Detail>,
}

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
enum Action {
    ReplaceText,
    ReplaceSection,
    ReplaceBody,
    SetTags,
}

pub(super) fn check_frame(args: &Value) -> Result<(), crate::save::wire::BadField> {
    use crate::save::wire::read;

    let wire: Wire = read(args, "args")?;
    let shared = ["note", "why", "action", "unlinked_reason", "review", "preview", "detail"];
    let action: &[&str] = match wire.action {
        Action::ReplaceText => &["old_text", "new_text", "replace_all", "edits", "retire_units"],
        Action::ReplaceSection => &["heading", "new_text", "position", "create_missing", "retire_units"],
        Action::ReplaceBody => &["body", "tags", "retire_units"],
        Action::SetTags => &["tags"],
    };
    if let Some(key) = args.as_object().ok_or("args")?.keys()
        .find(|key| !shared.contains(&key.as_str()) && !action.contains(&key.as_str()))
    {
        return Err(format!("args.{key}"));
    }
    let missing = match wire.action {
        Action::ReplaceText if wire.edits.is_none() && wire.old_text.is_none() => "old_text",
        Action::ReplaceText if wire.edits.is_none() && wire.new_text.is_none() => "new_text",
        Action::ReplaceSection if wire.heading.is_none() => "heading",
        Action::ReplaceSection if wire.new_text.is_none() => "new_text",
        Action::ReplaceBody if wire.body.is_none() => "body",
        Action::SetTags if wire.tags.is_none() => "tags",
        _ => return Ok(()),
    };
    Err(format!("args.{missing}"))
}

/// One text for another.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Pair {
    pub(super) old_text: String,
    pub(super) new_text: String,
    pub(super) replace_all: Option<bool>,
}

pub(super) struct Call {
    note: String,
    why: String,
    change: Change,
    /// Why the note has no relation (`unlinked_reason`).
    reason: Option<String>,
    review: Option<Previewed>,
    /// The units that the new text may leave out.
    retired: Option<Vec<String>>,
}

pub(super) enum Change {
    Text(Pair),
    Batch(Vec<Pair>),
    Section { heading: String, position: Position, is_made: bool, text: String },
    Body(String),
    Tags(Vec<String>),
}

/// What a command that chose the edit itself asks of it.
pub(super) struct Chosen<'a> {
    /// How the audit rows name the save.
    pub(super) command: &'static str,
    /// The relation that the caller accepted, and the path of the page that it leads to.
    pub(super) edge: Option<(&'a str, &'a str)>,
    /// Refuses another page than the one of the choice: by its path, and by the hash and the body of its text.
    pub(super) fits: &'a dyn Fn(&str, &str, &str) -> Result<(), Refusal>,
    /// The answer of the command around that of the edit.
    pub(super) answer: &'a dyn Fn(J) -> J,
}

impl Call {
    /// The edit alone. Refuses words that this engine does not write as Python does.
    pub(super) fn of(note: String, why: String, change: Change, rules: &Rules) -> Result<Self, Refusal> {
        let given: Vec<&String> = match &change {
            Change::Text(pair) => vec![&pair.new_text],
            Change::Batch(pairs) => pairs.iter().map(|pair| &pair.new_text).collect(),
            Change::Section { heading, text, .. } => vec![heading, text],
            Change::Body(text) => vec![text],
            Change::Tags(_) => Vec::new(),
        };
        for text in given.into_iter().chain([&why]) {
            require(is_plain(text, rules) && has_plain_lines(text), ArgsUnported)?;
        }
        // The log writes a link in another way, and quotes each line of what it is told.
        let is_line = |text: &str| !text.contains("[[") && !text.contains(is_line_end);
        let is_told = !matches!(&change, Change::Section { heading, .. } if !is_line(heading));
        require(is_told && is_line(strip(&why)) && !strip(&why).is_empty(), ArgsUnported)?;
        Ok(Call { note, why, change, reason: None, review: None, retired: None })
    }
}

fn read(args: &Value, rules: &Rules) -> Result<Call, Refusal> {
    let wire = Wire::deserialize(args).map_err(|_| back(ArgsUnported))?;
    require(wire.preview != Some(true), ArgsUnported)?; // it commits nothing
    let (pair, section) = ((wire.old_text, wire.new_text), (wire.heading, wire.position, wire.create_missing));
    // What each action takes besides its own fields is an error that Python words.
    let (parts, whole) = ((pair, wire.replace_all, wire.edits), (section, wire.body, wire.tags));
    let change = match (wire.action, parts, whole) {
        (Action::ReplaceText, ((Some(old), Some(new)), replace_all, None), ((None, None, None), None, None)) => {
            Change::Text(Pair { old_text: old, new_text: new, replace_all })
        }
        (Action::ReplaceText, ((None, None), None, Some(edits)), ((None, None, None), None, None)) => {
            Change::Batch(edits)
        }
        // Only the id of the page tells which text the caller has read.
        (Action::ReplaceBody, ((None, None), None, None), ((None, None, None), Some(body), None)) => {
            require(is_short_id(&wire.note), ArgsUnported)?;
            Change::Body(body)
        }
        (Action::SetTags, ((None, None), None, None), ((None, None, None), None, Some(tags))) => {
            require(wire.retire_units.is_none(), ArgsUnported)?;
            Change::Tags(clean_tags(tags, rules)?)
        }
        (Action::ReplaceSection, ((None, Some(text)), None, None), ((Some(heading), position, made), None, None)) => {
            let position = position.unwrap_or_default();
            Change::Section { heading, position, is_made: made == Some(true), text }
        }
        _ => return Err(back(ArgsUnported)),
    };
    let call = Call::of(wire.note, wire.why, change, rules)?;
    let review = wire.review.map(Previewed::read).transpose()?;
    Ok(Call { reason: reason(wire.unlinked_reason)?, review, retired: wire.retire_units, ..call })
}

/// What the caller's words become on the page, and what the caller sees of the page.
pub(super) struct Writer<'a, 's> {
    pub(super) store: &'a Connection,
    pub(super) rules: &'a Rules,
    pub(super) inputs: &'a Inputs,
    pub(super) names: &'a Names<'s>,
}

impl Writer<'_, '_> {
    /// The body with one text for another, and what the caller learns of the links in the new one.
    pub(super) fn replaced(&self, body: &str, pair: &Pair) -> Result<(String, Vec<String>), Refusal> {
        require(pair.old_text != pair.new_text, ArgsUnported)?;
        let view = View::of(body, |target| self.title(target))?;
        // Python words what it learns of a text once, however often the text goes in.
        let (mut known, mut warnings) = (HashMap::<String, String>::new(), Vec::new());
        let written = |text: &str| {
            if let Some(written) = known.get(text) {
                return Ok(written.clone());
            }
            let made = self.written(text)?;
            warnings.extend(made.warnings);
            known.insert(text.to_owned(), made.text.clone());
            Ok(made.text)
        };
        let asked = (pair.old_text.as_str(), pair.new_text.as_str(), pair.replace_all == Some(true));
        Ok((replaced(body, &view, asked, written)?, warnings))
    }

    fn written(&self, text: &str) -> Result<links::Written, Refusal> {
        links::written(text, self.names, &self.inputs.layout, &self.rules.editor)
    }

    /// The one page that a target leads to.
    fn page(&self, target: &str) -> Result<Option<String>, Refusal> {
        Ok(match self.names.find(target, &self.inputs.layout)? {
            Found::Pages(_, mut paths) if paths.len() == 1 => paths.pop(),
            _ => None,
        })
    }

    /// What a link's target reads as: its page's title, where that title leads back to the page.
    fn title(&self, target: &str) -> Result<Option<String>, Refusal> {
        let Some(path) = self.page(target)? else { return Ok(None) };
        let title = "SELECT title FROM pages WHERE path = ? AND in_vault = 1";
        let title = match self.store.query_row(title, [&path], |row| row.get(0)).optional()? {
            Some(title) => title,
            None => self.rules.loose.get(&path).and_then(|(title, _)| title.clone()),
        };
        let title = strip(title.as_deref().unwrap_or_default());
        let link = format!("[[{title}]]");
        let is_link = !title.is_empty() && !title.contains(MARKS) && live(&link).first() == Some(&(0..link.len()));
        if !is_link || self.page(title)?.as_ref() != Some(&path) || self.is_withheld(&path)? {
            return Ok(None);
        }
        Ok(Some(format!("{title}{}", target.find('#').map_or("", |at| &target[at..]))))
    }

    /// Whether no caller reads the title of the page: the access rules exclude it, or a correction replaced it.
    fn is_withheld(&self, path: &str) -> Result<bool, Refusal> {
        let place = self.inputs.place(self.store, path)?;
        if place.tier == EXCLUDED {
            return Ok(true);
        }
        let Some(new) = &self.rules.new else {
            require(place.lane.is_none(), VaultLayout)?; // the rules of such a vault do not name the replaced sources
            return Ok(false);
        };
        if new.corrected.is_empty() {
            return Ok(false);
        }
        // A part or a frame of a source is replaced with it, and only its folder tells whose it is.
        let folder = path.rsplit('/').nth(1).unwrap_or_default();
        require(!folder.ends_with(PARTS) && !folder.ends_with(FRAMES), PageUnported)?;
        Ok(id_at(self.store, path)?.is_some_and(|id| new.corrected.contains(&id)))
    }
}

pub fn plan(request: &Request, store: &Connection) -> Result<Plan, Refusal> {
    let vault = Vault::of(request, store)?;
    let call = read(&request.args, &vault.rules)?;
    made(request, store, &vault, call, None)
}

/// The edit, as `edit_memory` or as the command that chose it.
pub(super) fn made(
    request: &Request,
    store: &Connection,
    vault: &Vault,
    call: Call,
    chosen: Option<Chosen>,
) -> Result<Plan, Refusal> {
    let (inputs, rules) = (&*vault.inputs, &vault.rules);
    settled(store, inputs, rules)?;
    // Python brings the index pages up to date on every edit.
    rules.listing.as_ref().ok_or_else(|| back(VaultLayout))?.check(store)?;
    let names = Resolver::over(store, inputs, rules)?;
    let held = Held::load(store, inputs, names.page(&call.note)?)?;
    let mut times = clock(&request.given)?;
    if let Some(preview) = &call.review {
        times[1] = preview.stamp(request.given.at_ns)?.to_owned();
    }
    let [_, second] = &times;

    let writer = Writer { store, rules, inputs, names: names.names() };
    let mut body = edited::body(&held.text.stored).to_owned();
    let (mut warnings, mut tagged) = (Vec::new(), None);
    let (op, changed) = match &call.change {
        Change::Text(pair) => {
            (body, warnings) = writer.replaced(&body, pair)?;
            (OPERATION, "body (surgical)".to_owned())
        }
        Change::Batch(pairs) => {
            require(!pairs.is_empty(), ArgsUnported)?;
            for pair in pairs {
                let (next, told) = writer.replaced(&body, pair)?;
                body = next;
                warnings.extend(told);
            }
            (BATCH, format!("body ({} surgical edits)", pairs.len()))
        }
        Change::Section { heading, position, is_made, text } => {
            let written = writer.written(text)?;
            warnings = written.warnings;
            body = sectioned(&body, heading, *position, *is_made, &written.text)?;
            (OPERATION, format!("body (section: {heading})"))
        }
        Change::Body(text) => {
            let written = writer.written(text)?;
            (body, warnings) = (written.text, written.warnings);
            (OPERATION, "body".to_owned())
        }
        Change::Tags(tags) => {
            let new = rules.new.as_ref().ok_or_else(|| back(VaultLayout))?;
            tags::check(store, tags, new, &rules.routing.words)?;
            tagged = Some(tags.as_slice());
            (OPERATION, "tags".to_owned())
        }
    };
    // An edit of one section keeps the end of the page as it is.
    let write = if matches!(call.change, Change::Section { .. }) { rendered } else { edited };
    let new = held.with(store, inputs, write(&held.text.stored, &body, second, tagged))?;
    // An edit that changes nothing has no entry in the history.
    let has_new_tags = new.text.fields.get("tags") != held.text.fields.get("tags");
    require(new.text.body != held.text.body || has_new_tags, PageUnported)?;
    if retires(call.retired.as_deref(), &new.text.body)? {
        require(!links::may_name_a_unit(store, &inputs.layout, rules, &held.path)?, PageUnported)?;
    }

    let page = |text| if tagged.is_none() { held.edited_page(store, vault, text) } else { held.page(store, vault, text) };
    let (before, after) = (page(&held.text)?, page(&new.text)?);
    if let Some(chosen) = &chosen {
        (chosen.fits)(&held.path, &before.source_hash, edited::body(&held.text.stored))?;
    }
    let (note, units) = (Side::of(&after, rules)?, units(&after)?);
    // Python keeps no note without a unit. The page of an Entity or of a skill may have none.
    require(!units.is_empty() || !own_type(&after, rules)?.1.is_compiled, PageUnported)?;
    let reason = review::kept(call.reason.as_deref(), &after, rules, &mut warnings)?;
    let note = Note { rules, inputs, side: &note, units: &units };
    let mut others = Others::new(store, inputs, rules);
    let told = [rows(&before, rules)?.0, rows(&after, rules)?.0];
    // A relation of a skill counts for nothing, and what Python says of one is not ported.
    require(!is_skill(&after) || told.iter().all(Vec::is_empty), PageUnported)?;
    let was = Side::of(&before, rules)?;
    let sides = (Some((told[0].as_slice(), &was)), (told[1].as_slice(), note.side));
    let accepted = chosen.as_ref().and_then(|chosen| chosen.edge);
    let gained = gained_or_accepted(sides.0, sides.1, names.names(), &mut others, accepted)?;
    let told = ([&*told[0], &told[1]], gained);
    let record = logged::edited(&held, &after, rules, (op, &call.why), &times, told)?;
    let told = format!("> Edit via evermatter. {} Changed: {changed}.{record}", strip(&call.why));
    let (held, before, after) = (&held, &before, &after);
    let edit = Edit {
        command: chosen.as_ref().map_or(COMMAND, |chosen| chosen.command),
        operation: OPERATION,
        logged: (op, second, told),
        stamp: second,
        why: Some(call.why.clone()),
        reason,
        review: call.review.as_ref(),
        relations: None,
        has_judged: true,
        named: None,
        warnings: &warnings,
        archive: Archive::Token(logged::edit_token(held, after, (op, &call.why), second)),
        advice: if matches!(call.change, Change::Tags(_)) { &[] } else { &NEW_BODY },
    };
    let sides = Sides { request, store, vault, held, before, after, note };
    let leaf = |semantic: J, warnings: &[String]| {
        let mut leaf = vec![("path", J::str(&held.path))];
        if let Change::Batch(pairs) = &call.change {
            leaf.push(("edits_applied", J::Int(pairs.len() as i64)));
        }
        leaf.extend([("warnings", texts(warnings)), ("semantic", semantic)]);
        let leaf = object(leaf);
        Ok(match &chosen {
            Some(chosen) => (chosen.answer)(leaf),
            None => leaf,
        })
    };
    sides.plan(names.names(), edit, new.body.clone(), others, request.given.ids(), leaf)
}
