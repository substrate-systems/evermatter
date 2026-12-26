//! The parts of a domain pack that an install or an upgrade holds for the owner (`domain_packs.held.findings`), read
//! from the pack's record alone.
//!
//! Python says that it does not know when a record is not whole. So each condition of `record.pack_document` that does
//! not hold hands the call back.

use std::collections::BTreeSet;
use std::io;
use std::path::Path;

use serde::Deserialize;

use super::Frame;
use crate::audit::corpus::Corpus;
use crate::audit::finding::{Finding, Outcome};
use crate::audit::holds;
use crate::dataset::rows::parse;
use crate::held::Root;
use crate::json::J;
use crate::protocol::Reason;
use crate::read::steady_file;
use crate::sha256;

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// `record.directory`, below the vault.
    folder: String,
    record_version: i64,
    /// `PAGE_SIZE`: how many records one call reads.
    page: usize,
    /// `STATES`, and those of them that stand for work that is not finished.
    states: Vec<String>,
    unfinished: Vec<String>,
    /// The fields of `PackRecord`.
    fields: BTreeSet<String>,
    actions: BTreeSet<String>,
    create: String,
    /// `KIND_SKILL` and `KIND_COLLECTION`.
    skill: String,
    collection: String,
    created: String,
    mapped: String,
    /// The reasons of a hold that have words of their own.
    blocking: String,
    refused: String,
    deleted: String,
}

fn is_hex(text: &str) -> bool {
    text.bytes().all(|byte| matches!(byte, b'0'..=b'9' | b'a'..=b'f'))
}

fn text<'a>(value: &'a J, name: &str) -> Option<&'a str> {
    match value.get(name) {
        Some(J::Str(text)) => Some(text),
        _ => None,
    }
}

/// A field that is an object, or is not there.
fn object<'a>(value: &'a J, name: &str) -> Option<&'a [(String, J)]> {
    match value.get(name) {
        Some(J::Obj(entries)) => Some(entries),
        None => Some(&[]),
        _ => None,
    }
}

/// A field that is a list, or is not there.
fn list<'a>(value: &'a J, name: &str) -> Option<&'a [J]> {
    match value.get(name) {
        Some(J::Arr(items)) => Some(items),
        None => Some(&[]),
        _ => None,
    }
}

fn is_text(value: &J) -> bool {
    matches!(value, J::Str(_))
}

/// The keys of the records in their order (`record._keys`), at most `most` of them.
fn keys(root: &Root, folder: &str, most: usize) -> Result<Vec<String>, Reason> {
    let list = |path: &str| -> Result<Vec<String>, Reason> {
        let mut names = Vec::new();
        for entry in root.list(path).map_err(|_| Reason::VaultLayout)? {
            // Python passes by a name that is no text as it passes by any other.
            names.extend(entry.map_err(|_| Reason::VaultLayout)?.file_name().into_string().ok());
        }
        names.sort();
        Ok(names)
    };
    match root.look(folder) {
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(Vec::new()),
        found => found.map_err(|_| Reason::VaultLayout)?,
    };
    let branch = |name: &String| name.len() == 2 && is_hex(name);
    let mut found = Vec::new();
    for first in list(folder)?.into_iter().filter(branch) {
        for second in list(&format!("{folder}/{first}"))?.into_iter().filter(branch) {
            for name in list(&format!("{folder}/{first}/{second}"))? {
                if let Some(rest) = name.strip_suffix(".json").filter(|rest| rest.len() == 60 && is_hex(rest)) {
                    found.push(format!("{first}{second}{rest}"));
                    if found.len() == most {
                        return Ok(found);
                    }
                }
            }
        }
    }
    Ok(found)
}

pub fn check(corpus: &Corpus, state: &Frame, _wanted: &BTreeSet<String>) -> Result<Outcome, Reason> {
    let rules = &state.indexes.parts;
    let vault = Path::new(&corpus.reader.state.vault.root);
    let root = Root::open(vault).map_err(|_| Reason::VaultLayout)?;
    let mut found = keys(&root, &rules.folder, rules.page + 1)?;
    let more = found.len() > rules.page;
    found.truncate(rules.page);
    let mut outcome = Outcome::default();
    for key in found {
        corpus.control.stop_reason().map_or(Ok(()), Err)?;
        let path = format!("{}/{}/{}/{}.json", rules.folder, &key[..2], &key[2..4], &key[4..]);
        let (bytes, _) = steady_file(vault, &path).ok_or(Reason::PageUnported)?;
        let document = std::str::from_utf8(&bytes).ok().and_then(parse).ok_or(Reason::PageUnported)?;
        let pack = rules.pack(&document, &key).ok_or(Reason::PageUnported)?;
        let mut parts: Vec<&(String, J)> = object(pack, "parts").ok_or(Reason::PageUnported)?.iter().collect();
        parts.sort_by(|left, right| left.0.cmp(&right.0));
        for (_, part) in parts {
            if !matches!(part, J::Obj(_)) {
                return Err(Reason::PageUnported);
            }
            if part.get("held").is_some_and(|held| *held != J::Null) {
                outcome.findings.push(rules.finding(pack, part).ok_or(Reason::PageUnported)?);
            }
        }
    }
    if more {
        outcome.coverage.push((super::HELD, J::str("partial")));
    }
    Ok(outcome)
}

impl Rules {
    /// `record.read_document`: the pack of a record that is whole.
    fn pack<'a>(&self, document: &'a J, key: &str) -> Option<&'a J> {
        let pack = document.get("pack").filter(|_| document.get("record_version") == Some(&J::Int(self.record_version)))?;
        let J::Obj(entries) = pack else { return None };
        let named = ["version", "plan_id", "source"].iter().all(|name| text(pack, name).is_some());
        if !named || !entries.iter().all(|(name, _)| self.fields.contains(name)) {
            return None;
        }
        if sha256::hex_digest(text(pack, "id")?.as_bytes()) != key {
            return None;
        }
        let state = text(pack, "state").filter(|state| self.states.iter().any(|known| known == state))?;
        let whole = matches!(pack.get("capabilities")?, J::Arr(items) if items.iter().all(|item| matches!(item, J::Obj(_))));
        let plan = pack.get("plan").filter(|plan| whole && matches!(plan, J::Obj(_)))?;
        object(pack, "earlier_sources")?;
        let identities = object(pack, "creation_ids")?;
        if !identities.iter().all(|(_, id)| matches!(id, J::Str(id) if !id.is_empty())) {
            return None;
        }
        if !object(pack, "completed")?.iter().all(|(_, outcome)| is_text(outcome)) {
            return None;
        }
        let parts = list(plan, "parts")?;
        let mut ids = BTreeSet::new();
        for part in parts {
            if !self.planned(part) || !ids.insert(text(part, "id")?) {
                return None;
            }
        }
        if !matches!(pack.get("dropped"), None | Some(J::Null))
            && !["install", "upgrade"].contains(&text(pack, "dropped")?)
        {
            return None;
        }
        let taking = pack.get("taking");
        if !object(pack, "taking")?.is_empty() && !["id", "after", "base"].iter().all(|name| taking.is_some_and(|taking| text(taking, name).is_some())) {
            return None;
        }
        let pending = text(pack, "switch_pending").is_some_and(|pending| ["install", "upgrade"].contains(&pending));
        if pending || self.unfinished.iter().any(|known| known == state) {
            let reserved = |part: &J| {
                let kind = text(part, "kind").unwrap_or_default();
                text(part, "action") != Some(self.create.as_str())
                    || (kind != self.skill && kind != self.collection)
                    || identities.iter().any(|(id, _)| Some(id.as_str()) == text(part, "id"))
            };
            let resolutions = matches!(plan.get("resolutions")?, J::Obj(all)
                if all.iter().all(|(_, one)| matches!(one, J::Obj(one) if one.len() == 1)));
            let confirmed = ["strategy", "source_digest", "observed_digest"].iter().all(|name| text(plan, name).is_some());
            if !parts.iter().all(reserved) || parts.is_empty() || !resolutions || !confirmed {
                return None;
            }
        }
        if plan.get("observed_digest").is_some() && fingerprint(plan) != text(pack, "plan_id")? {
            return None;
        }
        Some(pack)
    }

    /// `_valid_plan_part`.
    fn planned(&self, part: &J) -> bool {
        let texts = |name: &&str| list(part, name).is_some_and(|items| items.iter().all(is_text));
        ["id", "kind"].iter().all(|name| text(part, name).is_some())
            && text(part, "action").is_some_and(|action| self.actions.contains(action))
            && ["target", "page"].iter().all(|name| part.get(name).is_some_and(|value| *value == J::Null || is_text(value)))
            && ["adds", "accepted", "optional_fields"].iter().all(texts)
            && part.get("before_hash").is_none_or(|hash| *hash == J::Null || is_text(hash))
    }

    /// `held._finding` of a part with `held`.
    fn finding(&self, pack: &J, part: &J) -> Option<Finding> {
        let held = part.get("held").filter(|held| matches!(held, J::Obj(_)))?;
        if !object(part, "base_skill_paths")?.iter().all(|(_, path)| is_text(path)) {
            return None;
        }
        let bound = |target: &J| text(target, "id").is_some() && text(target, "page").is_some();
        if !object(part, "base_collections")?.iter().all(|(_, target)| bound(target)) {
            return None;
        }
        let (id, kind, disposition) = (text(part, "id")?, text(part, "kind")?, text(part, "disposition")?);
        let (pack_id, version) = (text(pack, "id")?, text(pack, "version")?);
        let optional = |value: &J, name: &str| match value.get(name) {
            None | Some(J::Null) => Some(None),
            Some(J::Str(text)) => Some(Some(text.clone())),
            _ => None,
        };
        let (reason, base) = (optional(held, "reason")?, optional(part, "base_version")?);
        let differs = held.get("differences").is_some_and(holds);
        let is = |known: &String| reason.as_ref() == Some(known);
        let label = match reason.as_deref() {
            Some(reason) if reason == self.blocking && !differs => "mapped collection unverified".to_owned(),
            Some(reason) if reason == self.refused => "update refused".to_owned(),
            Some("") | None => "part mismatch".to_owned(),
            Some(reason) => reason.replace('_', " "),
        };
        let mut detail = format!("Pack {pack_id} {version} · part {id} · {label}");
        if let Some(base) = base.as_deref().filter(|base| !base.is_empty() && *base != version) {
            detail.push_str(&format!(" · base {base}"));
        }
        if is(&self.blocking) || (kind != self.skill && disposition == self.created) {
            detail.push_str(" · managed skills off");
        }
        let blocking = list(held, "blocking")?;
        if !blocking.iter().all(is_text) {
            return None;
        }
        let target = || optional(part, "target")?;
        let page = if kind == self.skill {
            target()?
        } else {
            let planned = list(pack.get("plan")?, "parts")?.iter().find(|planned| text(planned, "id") == Some(id));
            match planned.and_then(|planned| text(planned, "page")).filter(|page| !page.is_empty()) {
                Some(page) => page.to_owned(),
                None => target()?,
            }
        };
        let base = base.map_or(J::Null, J::Str);
        let change = J::Arr(vec![J::str(version), base.clone(), held.clone()]).canonical();
        let mut meta = vec![
            ("pack", J::str(pack_id)),
            ("part", J::str(id)),
            ("pack_version", J::str(version)),
            ("base_version", base),
            ("review_partition", J::Str(format!("{}:{pack_id}:{id}", super::HELD))),
            ("signal_version", J::Str(sha256::hex_digest(change.as_bytes()))),
        ];
        meta.extend(held.get("note").filter(|note| holds(note)).map(|note| ("note", note.clone())));
        meta.extend([
            ("reason", reason.clone().map_or(J::Null, J::Str)),
            ("blocking", J::Arr(blocking.to_vec())),
            ("proposed", held.get("proposed").cloned().unwrap_or(J::Obj(Vec::new()))),
        ]);
        Some(Finding {
            category: super::HELD,
            severity: "warn",
            path: page,
            detail,
            proposed_fix: Some(self.resolved_by(id, kind, disposition, reason.as_deref(), differs, blocking)),
            meta: Some(J::obj(meta)),
            ..Finding::default()
        })
    }

    /// `_how_to_resolve`: the calls that settle the part.
    fn resolved_by(
        &self, id: &str, kind: &str, disposition: &str, reason: Option<&str>, differs: bool, blocking: &[J],
    ) -> String {
        let first = format!(
            "Call pack.preview with the pack source and the resolution {{\"{id}\": {{\"take_pack\": true}}}}, then \
             pack.install with its plan_id; with a source of a higher version, call pack.upgrade instead. "
        );
        let kept = || first.replace("take_pack", "keep_mine");
        if reason == Some(self.blocking.as_str()) {
            if !differs {
                return "Check access to the mapped collection. Restore it if missing, then call pack.enable to check it \
                        again."
                    .to_owned();
            }
            let names: Vec<&str> = blocking
                .iter()
                .filter_map(|name| match name {
                    J::Str(name) => Some(name.as_str()),
                    _ => None,
                })
                .collect();
            let names = names.join(", ");
            let names = if names.is_empty() { "the differences" } else { &names };
            return format!(
                "{first}Use \"take_pack\" to add the pack's optional fields to your collection, \"keep_mine\" to keep it as \
                 it is, or \"accept_differences\" to accept {names}."
            );
        }
        if disposition == self.mapped && kind == self.skill {
            return format!("{}Use \"keep_mine\" to record the pack's new text as the base and keep your skill.", kept());
        }
        if reason == Some(self.deleted.as_str()) {
            return format!(
                "{}Use \"keep_mine\" to leave it deleted, or restore it first and then use \"take_pack\".",
                kept()
            );
        }
        format!(
            "{first}Use \"take_pack\" to replace your part with the pack's version, or \"keep_mine\" to keep yours and record \
             the pack's version as the base."
        )
    }
}

/// `record.plan_fingerprint`: the digest of the plan's sorted text, in which only ASCII stands as it is.
fn fingerprint(plan: &J) -> String {
    let mut ascii = String::new();
    for character in plan.canonical().chars() {
        if character < '\u{7f}' {
            ascii.push(character);
        } else {
            for unit in character.encode_utf16(&mut [0; 2]) {
                ascii.push_str(&format!("\\u{unit:04x}"));
            }
        }
    }
    sha256::hex_digest(ascii.as_bytes())
}
