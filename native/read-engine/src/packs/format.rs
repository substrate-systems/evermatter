//! Pack format 1 (`format.parse`): the files of a pack, read into its parts and its digest.
//!
//! Python words an error for each rule that a pack breaks, so the engine refuses there and gives no reason. A pack that
//! passes here must pass there: a rule that is ported in part is ported to the strict side.

use std::collections::{BTreeMap, BTreeSet};

use serde::Deserialize;

use super::record::is_slug;
use super::yaml_text::{self, holds, openings, MAX_LINK_OPENINGS_PER_PACK};
use super::UNPORTED;
use crate::fold;
use crate::json::J;
use crate::protocol::Reason;
use crate::read::{self, py_strip};
use crate::sha256;
use crate::shown;
use crate::store::Control;
use crate::yaml::Y;

pub(super) const FORMAT_VERSION: i64 = 1;
pub(super) const PACK_FILE: &str = "pack.yaml";
const README: &str = "README.md";
const MAX_TITLE: usize = 80;
pub(super) const MAX_PARTS: usize = 64;
const MAX_SKILL_PARTS: usize = 12;
const MAX_SKILL_FRONTMATTER_BYTES: usize = 4 << 10;
const MAX_VOCABULARY_TEXT_BYTES: usize = 128 << 10;

// The keys and the kinds that pack format 1 fixes.
const ROOT_KEYS: [&str; 7] = ["pack_format", "id", "version", "title", "description", "parts", "capabilities"];
const PART_KEYS: [&str; 5] = ["id", "kind", "file", "path", "registry"];
pub(super) const CAPABILITY_KEYS: [&str; 5] = ["id", "description", "optional", "used_by", "without_it"];
pub(super) const COLLECTION: &str = "collection";
pub(super) const SKILL: &str = "skill";
pub(super) const VOCABULARY: &str = "vocabulary";

/// `state.packs.format` of the frame: what the format asks of the registries and of the vault's own names.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// The most keys that each vocabulary registry holds, by its name.
    registries: BTreeMap<String, usize>,
    /// `format.SYSTEM_KEYS`: the header keys that the vault writes.
    system_keys: BTreeSet<String>,
    /// `format.ROW_KEYS` and `format.STORAGE_KEY`: the header keys that no manifest of a pack has.
    row_keys: BTreeSet<String>,
    /// `structured_collections.MAX_SCHEMA_FIELDS`.
    max_fields: usize,
    /// `structured_collections.MANIFEST_FILENAME` and `vault_skills.SKILL_FILE`.
    manifest: String,
    skill: String,
    /// The first folders, case-folded, below which no part may stand: the captured text, the packs themselves, the
    /// managed root's own names and what Evermatter reserves.
    closed_heads: BTreeSet<String>,
    /// The folder names, case-folded, that the walk of the content never enters.
    closed_names: BTreeSet<String>,
}

/// One part as its author wrote it.
#[derive(Debug)]
pub struct Part {
    pub(super) id: String,
    kind: String,
    file: String,
    path: Option<String>,
    registry: Option<String>,
    /// How many links the part opens, in its text or in its loaded values.
    openings: usize,
    /// The size of the part's text.
    bytes: usize,
    pub(super) front: Y,
    body: String,
    /// The keys that a vocabulary part adds.
    entries: Vec<String>,
    /// The parts that its symbols name: references, the capture method, then links.
    depends_on: Vec<String>,
}

#[derive(Debug)]
pub struct Pack {
    pub id: String,
    pub version: String,
    pub parts: Vec<Part>,
    /// The hash of every file's name and bytes.
    pub digest: String,
}

impl Part {
    /// What the reply tells of a part. Its text stays in the engine.
    pub fn shown(&self) -> J {
        let named = |name: &Option<String>| name.as_ref().map_or(J::Null, J::str);
        J::obj([
            ("id", J::str(&self.id)),
            ("kind", J::str(&self.kind)),
            ("file", J::str(&self.file)),
            ("path", named(&self.path)),
            ("registry", named(&self.registry)),
            ("depends_on", J::Arr(self.depends_on.iter().map(J::str).collect())),
        ])
    }

    fn is(&self, kind: &str) -> bool {
        self.kind == kind
    }
}

/// `format.parse`.
pub fn parse(files: &BTreeMap<String, Vec<u8>>, rules: &Rules, control: &Control) -> Result<Pack, Reason> {
    let root = load(files.get(PACK_FILE).ok_or(UNPORTED)?, control)?;
    holds(known(&root, &ROOT_KEYS))?;
    holds(root.get("pack_format") == Some(&Y::Int(FORMAT_VERSION)))?;
    let (id, version) = (text(&root, "id")?, text(&root, "version")?);
    holds(is_slug(id) && is_version(version))?;
    let title = py_strip(text(&root, "title")?);
    text(&root, "description")?;
    holds(title.chars().count() <= MAX_TITLE && !title.contains(['\n', '\r']))?;
    let Some(Y::Seq(raw)) = root.get("parts") else { return Err(UNPORTED) };
    holds(!raw.is_empty() && raw.len() <= MAX_PARTS)?;
    let mut parts = raw.iter().map(|raw| part(raw, files, rules)).collect::<Result<Vec<_>, _>>()?;
    check_files(files, &parts, rules)?;
    for part in &mut parts {
        control.stop_reason().map_or(Ok(()), Err)?;
        read_part(part, files.get(&part.file).ok_or(UNPORTED)?, rules, control)?;
    }
    check_vocabulary(&parts, rules)?;
    holds(parts.iter().map(|part| part.openings).sum::<usize>() <= MAX_LINK_OPENINGS_PER_PACK)?;
    holds(parts.iter().filter(|part| part.is(SKILL)).count() <= MAX_SKILL_PARTS)?;
    let depends_on = parts.iter().map(|part| symbols(part, &parts, rules)).collect::<Result<Vec<_>, _>>()?;
    for (part, depends_on) in parts.iter_mut().zip(depends_on) {
        part.depends_on = depends_on;
    }
    check_capabilities(root.get("capabilities"), &parts)?;
    let listed: String = files.iter().map(|(name, bytes)| format!("{name}\0{}\n", sha256::hex_digest(bytes))).collect();
    Ok(Pack { id: id.to_owned(), version: version.to_owned(), parts, digest: sha256::hex_digest(listed.as_bytes()) })
}

/// `format._load_yaml`.
fn load(bytes: &[u8], control: &Control) -> Result<Y, Reason> {
    let text = std::str::from_utf8(bytes).map_err(|_| UNPORTED)?;
    yaml_text::require_plain_text(text)?;
    yaml_text::load(text, control)
}

/// Whether a value is a mapping with no key but these.
fn known(value: &Y, keys: &[&str]) -> bool {
    matches!(value, Y::Map(entries) if entries.iter().all(|(key, _)| keys.contains(&key.as_str())))
}

/// `format._text` without its trim: a text that is more than spaces.
fn text<'a>(of: &'a Y, key: &str) -> Result<&'a str, Reason> {
    match of.get(key) {
        Some(Y::Str(text)) if !py_strip(text).is_empty() => Ok(text),
        _ => Err(UNPORTED),
    }
}

/// `format.SEMVER.fullmatch`.
pub(super) fn is_version(version: &str) -> bool {
    let words = |text: &str, word: &dyn Fn(&str) -> bool| text.split('.').all(word);
    let label = |word: &str| !word.is_empty() && word.bytes().all(|byte| byte.is_ascii_alphanumeric() || byte == b'-');
    let number = |word: &str| {
        !word.is_empty() && word.bytes().all(|byte| byte.is_ascii_digit()) && (word == "0" || !word.starts_with('0'))
    };
    let (version, build) = version.split_once('+').map_or((version, None), |(version, build)| (version, Some(build)));
    let (core, early) = version.split_once('-').map_or((version, None), |(core, early)| (core, Some(early)));
    core.split('.').count() == 3
        && words(core, &number)
        && early.is_none_or(|early| {
            words(early, &|word| label(word) && (number(word) || !word.bytes().all(|byte| byte.is_ascii_digit())))
        })
        && build.is_none_or(|build| words(build, &label))
}

/// `format._header`: a part as `pack.yaml` declares it.
fn part(raw: &Y, files: &BTreeMap<String, Vec<u8>>, rules: &Rules) -> Result<Part, Reason> {
    let (id, kind) = (text(raw, "id")?, text(raw, "kind")?);
    holds(known(raw, &PART_KEYS) && is_slug(id) && [COLLECTION, SKILL, VOCABULARY].contains(&kind))?;
    let file = py_strip(text(raw, "file")?);
    holds(files.contains_key(file) && file != PACK_FILE)?;
    let (mut path, mut registry) = (None, None);
    if kind == VOCABULARY {
        holds(raw.get("path").is_none())?;
        registry = Some(py_strip(text(raw, "registry")?).to_owned());
    } else {
        holds(raw.get("registry").is_none())?;
        path = Some(managed_path(text(raw, "path")?, rules)?);
    }
    Ok(Part {
        id: id.to_owned(),
        kind: kind.to_owned(),
        file: file.to_owned(),
        path,
        registry,
        openings: 0,
        bytes: 0,
        front: Y::Null,
        body: String::new(),
        entries: Vec::new(),
        depends_on: Vec::new(),
    })
}

/// `format._managed_path`, for folders whose names each door of Python reads as they are written. Each reserved name but
/// the first folders of `closed_heads` starts with a dot or an underscore, or has a dot in it.
pub(super) fn managed_path(written: &str, rules: &Rules) -> Result<String, Reason> {
    let path = py_strip(written);
    for (at, name) in path.split('/').enumerate() {
        holds(read::plain_name(name) && !name.contains('.'))?;
        let folded = fold::casefold(name).ok_or(UNPORTED)?;
        holds(!rules.closed_names.contains(&folded) && (at > 0 || !rules.closed_heads.contains(&folded)))?;
    }
    Ok(path.to_owned())
}

/// `format._check_files`: each part has an id, a file and a place of its own, and no file is left over.
fn check_files(files: &BTreeMap<String, Vec<u8>>, parts: &[Part], rules: &Rules) -> Result<(), Reason> {
    let (mut ids, mut named, mut places) = (BTreeSet::new(), BTreeSet::new(), BTreeSet::new());
    let leaf = |file: &str| file.rsplit('/').next() == Some(&rules.skill);
    for part in parts {
        holds(ids.insert(&part.id) && named.insert(&part.file))?;
        if let Some(path) = &part.path {
            // The path is in its NFKC form already.
            holds(places.insert((&part.kind, fold::casefold(path).ok_or(UNPORTED)?)))?;
        }
        holds(part.is(SKILL) || !leaf(&part.file))?;
    }
    for (name, bytes) in files.iter().filter(|(name, _)| *name != PACK_FILE && !named.contains(name)) {
        holds(name == README)?;
        let text = std::str::from_utf8(bytes).map_err(|_| UNPORTED)?;
        holds(text.chars().all(|c| !c.is_control() || fold::is_space(c)))?;
    }
    Ok(())
}

/// `format._read_part`.
fn read_part(part: &mut Part, bytes: &[u8], rules: &Rules, control: &Control) -> Result<(), Reason> {
    let text = std::str::from_utf8(bytes).map_err(|_| UNPORTED)?;
    yaml_text::require_plain_text(text)?;
    part.bytes = bytes.len();
    part.openings = openings(text);
    if part.is(VOCABULARY) {
        // Only new keys, each with a mapping of its fields.
        let delta = load(bytes, control)?;
        holds(known(&delta, &["upsert"]))?;
        let Some(Y::Map(entries)) = delta.get("upsert") else { return Err(UNPORTED) };
        holds(!entries.is_empty() && entries.iter().all(|(_, entry)| matches!(entry, Y::Map(_))))?;
        part.entries = entries.iter().map(|(key, _)| key.clone()).collect();
        return Ok(());
    }
    let (front, header, body) = yaml_text::frontmatter(text, control)?;
    let Y::Map(entries) = &front else { return Err(UNPORTED) };
    holds(!entries.iter().any(|(key, _)| rules.system_keys.contains(key)))?;
    if part.is(COLLECTION) {
        holds(!entries.iter().any(|(key, _)| rules.row_keys.contains(key)))?;
        let schema = front.get("item_schema").filter(|schema| matches!(schema, Y::Map(_))).ok_or(UNPORTED)?;
        holds(!matches!(schema.get("fields"), Some(Y::Map(fields)) if fields.len() > rules.max_fields))?;
    } else {
        holds(header.len() <= MAX_SKILL_FRONTMATTER_BYTES)?;
        holds(matches!(front.get("status"), None | Some(Y::Null | Y::Str(_))))?;
        // `vault_skills.recognise`. A name that holds a link is shown without it.
        let name = self::text(&front, "name")?;
        self::text(&front, "description")?;
        holds(part.file.rsplit('/').next() == Some(&rules.skill) && !name.contains("[[") && !name.contains("]]"))?;
    }
    let mut values = Vec::new();
    yaml_text::strings(&front, false, &mut values);
    let decoded = openings(body) + values.into_iter().map(openings).sum::<usize>();
    part.openings = part.openings.max(decoded);
    part.body = body.to_owned();
    part.front = front;
    Ok(())
}

/// `format._check_vocabulary_totals`, and each key of a registry in one part.
fn check_vocabulary(parts: &[Part], rules: &Rules) -> Result<(), Reason> {
    let mut totals: BTreeMap<&String, (BTreeSet<&String>, usize)> = BTreeMap::new();
    for part in parts {
        let Some(registry) = &part.registry else { continue };
        let (keys, bytes) = totals.entry(registry).or_default();
        *bytes += part.bytes;
        for key in &part.entries {
            holds(keys.insert(key))?;
        }
    }
    for (registry, (keys, bytes)) in totals {
        let most = *rules.registries.get(registry).ok_or(UNPORTED)?;
        holds(keys.len() <= most && bytes <= MAX_VOCABULARY_TEXT_BYTES)?;
    }
    Ok(())
}

/// `format._check_symbols`: the ids of the parts that a part names, each once.
fn symbols(part: &Part, parts: &[Part], rules: &Rules) -> Result<Vec<String>, Reason> {
    let mut found: Vec<String> = Vec::new();
    if part.is(VOCABULARY) {
        return Ok(found);
    }
    let mut name = |id: &str| {
        if !found.iter().any(|named| named == id) {
            found.push(id.to_owned());
        }
    };
    // A symbol names a part of the one kind that its place takes.
    let typed = |value: &Y, kind: &str| match value {
        Y::Str(value) => {
            let id = value.strip_prefix('@').ok_or(UNPORTED)?;
            parts.iter().find(|part| part.id == id && part.is(kind)).map(|part| part.id.as_str()).ok_or(UNPORTED)
        }
        _ => Err(UNPORTED),
    };
    if part.is(COLLECTION) {
        for reference in references(&part.front) {
            name(typed(reference, COLLECTION)?);
        }
        if let Some(method) =
            part.front.get("capture").and_then(|capture| capture.get("method")).filter(|method| **method != Y::Null)
        {
            name(typed(method, SKILL)?);
        }
    }
    let mut texts = Vec::new();
    yaml_text::strings(&part.front, false, &mut texts);
    texts.push(&part.body);
    for text in texts.into_iter().filter(|text| text.contains("[[")) {
        // The scan of a page's text is ported for a text of the common line ends.
        holds(read::plain_text(text))?;
        for (start, end) in shown::links_outside_code(text) {
            let target = text[start + 2..end - 2].split('|').next().unwrap_or_default();
            // Python reads the target with each byte of code blanked.
            holds(!target.contains('`'))?;
            let page = py_strip(target.split('#').next().unwrap_or_default());
            match page.strip_prefix('@').filter(|id| is_slug(id)) {
                Some(id) => {
                    let named = parts.iter().find(|part| part.id == id && !part.is(VOCABULARY));
                    name(&named.ok_or(UNPORTED)?.id);
                }
                None => holds(!names_a_place(page, parts, rules)?)?,
            }
        }
    }
    Ok(found)
}

/// `symbols.reference_values`: what each field of a manifest refers to, in the order of the fields.
fn references(front: &Y) -> Vec<&Y> {
    fn entries(value: Option<&Y>) -> &[(String, Y)] {
        match value {
            Some(Y::Map(entries)) => entries,
            _ => &[],
        }
    }
    let fields = front.get("item_schema").and_then(|schema| schema.get("fields"));
    let mut found = Vec::new();
    for (_, field) in entries(fields) {
        let properties = entries(field.get("items").and_then(|items| items.get("properties")));
        let holders = std::iter::once(field).chain(properties.iter().map(|(_, property)| property));
        found.extend(holders.filter_map(|holder| holder.get("references")?.get("collection")));
    }
    found
}

/// Whether a link names the place of a part, which breaks when the part moves (`format._prose_symbols`).
fn names_a_place(page: &str, parts: &[Part], rules: &Rules) -> Result<bool, Reason> {
    let folded = |text: &str| fold::casefold(text).ok_or(UNPORTED);
    let whole = page.trim_matches('/');
    // Python drops the name of the managed root. Without a look at which name that is, both readings count.
    let below = whole.split_once('/').map_or(whole, |(_, below)| below);
    let mut named = BTreeSet::new();
    for page in [whole, below] {
        let page = page.strip_suffix(".md").unwrap_or(page);
        named.insert(folded(page)?);
        for leaf in [&rules.manifest, &rules.skill] {
            let leaf = leaf.strip_suffix(".md").unwrap_or(leaf);
            if let Some(folder) = page.strip_suffix(leaf).and_then(|page| page.strip_suffix('/')) {
                named.insert(folded(folder)?);
            }
        }
    }
    for path in parts.iter().filter_map(|part| part.path.as_ref()) {
        if named.contains(&folded(path)?) {
            return Ok(true);
        }
    }
    Ok(false)
}

/// `format.parse_capabilities` and `format.check_capability_skills`.
fn check_capabilities(raw: Option<&Y>, parts: &[Part]) -> Result<(), Reason> {
    let items = match raw {
        None => return Ok(()),
        Some(Y::Seq(items)) => items,
        Some(_) => return Err(UNPORTED),
    };
    let mut ids = BTreeSet::new();
    for item in items {
        holds(known(item, &CAPABILITY_KEYS) && CAPABILITY_KEYS.iter().all(|key| item.get(key).is_some()))?;
        text(item, "description")?;
        text(item, "without_it")?;
        holds(matches!(item.get("optional"), Some(Y::Bool(_))) && ids.insert(py_strip(text(item, "id")?)))?;
        let Some(Y::Seq(used_by)) = item.get("used_by") else { return Err(UNPORTED) };
        let skill =
            |named: &Y| matches!(named, Y::Str(id) if parts.iter().any(|part| part.id == *id && part.is(SKILL)));
        holds(used_by.iter().all(skill))?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_version_is_semantic() {
        for good in ["1.0.0", "0.2.3-01beta.0+build.001", "10.20.30", "1.0.0--", "1.0.0-a-b", "1.0.0+a-b", "1.0.0-0"] {
            assert!(is_version(good), "{good}");
        }
        for bad in [
            "one",
            "1.0",
            "1.0.0.0",
            "01.2.3",
            "1.2.3-01",
            "1.2.3-rc..1",
            "1.2.3+build.",
            "1.２.3",
            "1.0.0-",
            "1.0.0+",
            "1.0.0+a+b",
            "1.0.0\n",
            " 1.0.0",
            "v1.0.0",
            "1.0.0-õ",
        ] {
            assert!(!is_version(bad), "{bad}");
        }
    }
}
