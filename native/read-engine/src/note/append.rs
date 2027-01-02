//! What an append to a stored note stores and answers (`append_to_file.append_to_file`), as the operation
//! `files.append` of the public tool asks for it.
//!
//! An append leaves the header as it is, so `updated` keeps its old value and the save's token names no stamp. The new
//! text can finish a line, a list or a fence of the old one, so everything is derived from the whole page again.

use std::cell::OnceCell;

use rusqlite::Connection;
use serde::Deserialize;
use serde_json::{Map, Value};

use super::args::{has_plain_lines, is_plain};
use super::existing::{Archive, Edit, Held, Sides};
use super::names::{is_plain as is_plain_path, settled, Resolver};
use super::page::{is_reviewed, note_type, stored, Side};
use super::relations::Others;
use super::review;
use super::rules::Rules;
use super::terminal::{object, texts, Note};
use super::{back, require, units, Vault};
use crate::derive::inputs::Inputs;
use crate::derive::unicode::strip;
use crate::edge::text::append::{appended, grouped};
use crate::json::J;
use crate::protocol::Reason::{ArgsUnported, Governance, NameUnresolved, PageUnported};
use crate::save::plan::{Plan, Write};
use crate::save::{Refusal, Request};
use crate::sha256::hex_digest;

/// The operation of the public tool that this engine takes.
const ASKED: &str = "files.append";
/// How the audit rows name the save, how its history does, and how the log does.
const COMMAND: &str = "manage_memory_file";
const OPERATION: &str = "tier2_append";
const LOGGED: &str = "append_to_file";

/// A call as the public tool spells it (`public_surface.spelled`), which leaves out what has its default.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Wire {
    operation: String,
    arguments: Arguments,
    /// How long the reply is. Python words a reply of this tool that is asked for at another length.
    detail: Option<super::args::Detail>,
}

#[derive(Deserialize)]
struct Arguments {
    path: String,
    /// An append of nothing is a valid call that arrives without its text, because the empty text is the default.
    #[serde(default)]
    content: String,
    /// The operation takes more than this engine carries out. Python judges what else a call gives.
    #[serde(flatten)]
    more: Map<String, Value>,
}

pub(super) fn check_frame(args: &Value) -> Result<(), crate::save::wire::BadField> {
    let wire: Wire = crate::save::wire::read(args, "args")?;
    if wire.operation != ASKED {
        return Err("args.operation".to_owned());
    }
    Ok(())
}

impl Arguments {
    fn of(args: &Value) -> Result<Arguments, Refusal> {
        let wire = Wire::deserialize(args).map_err(|_| back(ArgsUnported))?;
        require(wire.operation == ASKED && wire.detail.is_none() && wire.arguments.more.is_empty(), ArgsUnported)?;
        Ok(wire.arguments)
    }
}

/// The stored Markdown page at the caller's path (`vault.resolve_under_vault`), which is below the managed folder also
/// where the caller leaves that folder out. A title or an id is no path.
pub(super) fn page(store: &Connection, inputs: &Inputs, rules: &Rules, written: &str) -> Result<String, Refusal> {
    let path = strip(written);
    require(is_plain_path(path) && path.ends_with(".md"), NameUnresolved)?;
    let path = if inputs.layout.is_full_path(path) { path.to_owned() } else { inputs.layout.join(path) };
    require(!inputs.loose_files.contains(&path), NameUnresolved)?;
    require(stored(store, &path)?.is_some(), NameUnresolved)?;
    require(path != rules.log, PageUnported)?;
    Ok(path)
}

/// Whether each carriage return of a text stands before a line feed.
pub(super) fn is_line_fed(text: &str) -> bool {
    !text.replace("\r\n", "\n").contains('\r')
}

/// The text whose hash stands for the page in a review (`semantic_contract.review_content_fingerprint`): with line
/// feeds only, and one at its end. No other edit of the engine leaves a page that is not so already.
pub(super) fn reviewed(text: &str) -> String {
    let mut text = text.replace("\r\n", "\n");
    if !text.ends_with('\n') {
        text.push('\n');
    }
    text
}

/// Whether a save of this note stored why it has no relation. Such a decision is found by the page's fingerprint.
pub(super) fn is_decided(store: &Connection, rules: &Rules, id: &str) -> Result<bool, Refusal> {
    let folder = format!("{}/lifecycle/{id}", rules.reviews);
    let any = "SELECT EXISTS (SELECT 1 FROM store_pages
               WHERE path >= ?1 || '/' AND path < ?1 || '0' AND path <> ?1 || '/prepared.json')";
    Ok(store.query_row(any, [&folder], |row| row.get(0))?)
}

/// The token without the stamp that every other edit names in it.
fn unstamped(token: &str) -> Option<String> {
    let mut bound: serde_json::Map<String, Value> = serde_json::from_slice(&review::bytes(token)?).ok()?;
    bound.remove("stamp")?;
    Some(review::base64url(Value::Object(bound).to_string().as_bytes()))
}

pub fn plan(request: &Request, store: &Connection) -> Result<Plan, Refusal> {
    let vault = Vault::of(request, store)?;
    let (inputs, rules, given) = (&*vault.inputs, &vault.rules, &request.given);
    require(inputs.policy.scopes.is_empty(), Governance)?; // an access policy: Python makes the save
    let Arguments { path, content, .. } = Arguments::of(&request.args)?;
    let content = content.replace("\r\n", "\n");
    require(is_plain(&content, rules) && has_plain_lines(&content), ArgsUnported)?;
    settled(store, inputs, rules)?;
    let names = Resolver::over(store, inputs, rules)?;
    let held = Held::load(store, inputs, page(store, inputs, rules, &path)?)?;
    require(is_line_fed(&held.text.stored), PageUnported)?;
    let made = appended(&held.text.stored, &content);
    // An append of nothing to a page that ends its last line has no entry in the history.
    require(made.bytes > 0, ArgsUnported)?;
    let bytes = made.bytes;
    let new = held.with(store, inputs, Some(made.body))?;

    let (before, after) = (held.page(store, &vault, &held.text)?, held.page(store, &vault, &new.text)?);
    let (note, units) = (Side::of(&after, rules)?, units(&after)?);
    // Python keeps no note without a unit. The page of an Entity may have none.
    require(!units.is_empty() || !note_type(&after, rules)?.1.is_compiled, PageUnported)?;
    let id = &note.id;
    let is_reviewed_so = |text: &str| reviewed(text) == text;
    // `Sides::plan` finds the decisions of a page that takes a review only where the text is as a review reads it.
    let finds_all = is_reviewed_so(&held.text.stored) && is_reviewed_so(&new.text.stored);
    require(finds_all || !is_reviewed(&after, rules)? || !is_decided(store, rules, id)?, PageUnported)?;
    let note = Note { rules, inputs, side: &note, units: &units };
    let told = format!("> Appended {} bytes via evermatter Tier 2.", grouped(bytes));
    // The log has only the day, and Python writes no line that stands there already: a second append of as many bytes
    // to the page on one day leaves the log as it was.
    let title = inputs.layout.relative(held.path.strip_suffix(".md").unwrap_or(&held.path));
    let line = format!("## [{}] {LOGGED} | {title}\n\n{told}\n", given.day);
    let log = stored(store, &rules.log)?.ok_or_else(|| back(PageUnported))?;
    require(!log.text.contains(&line), PageUnported)?;

    let edit = Edit {
        command: COMMAND,
        operation: OPERATION,
        logged: (LOGGED, &given.day, told),
        stamp: &given.day, // only the token takes it, and it goes from there
        why: None,
        reason: None,
        review: None,
        relations: None,
        has_judged: false, // a text that states a new relation goes back
        named: None,
        warnings: &[],
        archive: Archive::Token(format!("tier2-append:{}:{}", held.base.sha256, after.source_hash)),
        advice: &[],
    };
    let sides = Sides { request, store, vault: &vault, held: &held, before: &before, after: &after, note };
    let token = OnceCell::new();
    let leaf = |mut semantic: J, warnings: &[String]| {
        let J::Obj(fields) = &mut semantic else {
            return Err(back(PageUnported));
        };
        let bound = fields.iter_mut().find(|(key, _)| key == "transition_token").map(|(_, value)| value);
        let Some(J::Str(bound)) = bound else {
            return Err(back(PageUnported));
        };
        *bound = unstamped(bound).ok_or_else(|| back(PageUnported))?;
        token.get_or_init(|| bound.clone());
        Ok(object(vec![
            ("path", J::str(&held.path)),
            ("bytes_appended", J::Int(bytes as i64)),
            ("warnings", texts(warnings)),
            ("semantic", semantic),
        ]))
    };
    let others = Others::new(store, inputs, rules);
    let mut plan = sides.plan(names.names(), edit, new.body.clone(), others, given.ids(), leaf)?;
    // The prepared transition holds the digest of the token that the answer gives, and the fingerprint of the new text.
    // A page that takes no review has none.
    let prepared = plan.writes.iter_mut().find_map(|write| match write {
        Write::Prepared { record, .. } => Some(&mut record.fields),
        _ => None,
    });
    if let Some(prepared) = prepared {
        let digest = hex_digest(token.get().ok_or_else(|| back(PageUnported))?.as_bytes());
        prepared.insert("transition_token_hash".to_owned(), digest.into());
        prepared.insert("after_fingerprint".to_owned(), review::fingerprint(id, &reviewed(&new.text.stored)).into());
    }
    Ok(plan)
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    /// Catches an argument that the engine leaves out of the save without a word.
    #[test]
    fn a_call_with_anything_else_goes_back() {
        let args = |more: &str| {
            let mut args = json!({"operation": ASKED, "arguments": {"path": "Quay.md", "content": "Oar"}});
            if !more.is_empty() {
                args["arguments"][more] = Value::Null;
            }
            args
        };
        let read = Arguments::of(&args("")).unwrap();
        assert_eq!((read.path.as_str(), read.content.as_str()), ("Quay.md", "Oar"));
        let bare = json!({"operation": ASKED, "arguments": {"path": "Quay.md"}});
        assert_eq!(Arguments::of(&bare).unwrap().content, "", "the public tool leaves an empty text out");
        for more in [
            "allow_curated",
            "draft_hash",
            "draft_id",
            "draft_token",
            "file_kind",
            "frontmatter",
            "overwrite",
            "relation_disposition",
            "relation_review_hash",
            "relation_review_reason",
            "semantic_transition_token",
            "validate_only",
        ] {
            assert!(Arguments::of(&args(more)).is_err(), "{more}");
        }
        let mut detailed = args("");
        detailed["detail"] = "full".into();
        assert!(Arguments::of(&detailed).is_err(), "Python words a longer reply");
        for other in ["create", "move", "delete", "recover", "reclassify", "classify", "list", "trash_list"] {
            let mut args = args("");
            args["operation"] = format!("files.{other}").into();
            assert!(Arguments::of(&args).is_err(), "{other}");
        }
    }

    #[test]
    fn a_page_is_reviewed_with_line_feeds_and_an_end() {
        assert_eq!(reviewed("Quay\r\nOar"), "Quay\nOar\n");
        assert_eq!(reviewed("Quay\n\n"), "Quay\n\n");
        assert!(is_line_fed("Quay\r\nOar\n") && !is_line_fed("Quay\rOar\n") && !is_line_fed("Quay\r\r\n"));
    }

    #[test]
    fn a_token_loses_its_stamp_and_nothing_else() {
        let token = |bound: Value| review::base64url(bound.to_string().as_bytes());
        let kept = json!({"version": 1, "path": "Quay — 港口.md", "exomem_version": "1.0"});
        let mut bound = kept.clone();
        bound["stamp"] = "2026-03-10".into();
        assert_eq!(unstamped(&token(bound)), Some(token(kept.clone())));
        assert_eq!(unstamped(&token(kept)), None);
    }
}
