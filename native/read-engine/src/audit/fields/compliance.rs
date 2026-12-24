//! What a page's header breaks: the grammar, the excluded names, and what its type asks for
//! (`audit._check_frontmatter_compliance`).

use std::collections::{BTreeSet, HashMap, HashSet};

use serde::Deserialize;

use crate::fold;
use crate::json::J;
use crate::protocol::Reason;
use crate::read;
use crate::yaml::Y;

use super::super::corpus::{Corpus, Page};
use super::super::finding::{Finding, Outcome};
use super::{header, listed, projects, quoted, quoted_all, Source};

pub const CATEGORY: &str = "frontmatter_compliance";

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    /// The registries of the note types and of the statuses.
    sources: Vec<Source>,
    /// The field that names a page's type and the one that names its status.
    type_field: String,
    status_field: String,
    /// `vault.EXCLUDED_FRONTMATTER_FIELDS`.
    excluded: HashSet<String>,
    types: HashMap<String, Type>,
    /// The token of each spelling of a status that the registry has.
    statuses: HashSet<String>,
    /// The call that adds a field, around the texts of the page's path and the field's name.
    call: [String; 3],
}

/// What an entry of the note types' registry says to this check.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Type {
    manifest: bool,
    connectable: bool,
    required: Vec<String>,
    projects_only: bool,
}

pub fn check(corpus: &Corpus, config: &Config, registered: &projects::Config) -> Result<Outcome, Reason> {
    let mut decided_by = super::held(&registered.sources, corpus)?;
    decided_by.extend(super::held(&config.sources, corpus)?);
    let mut findings = Vec::new();
    for page in corpus.pages()? {
        corpus.live()?;
        let mut add = |severity: &'static str, detail: String, fix: String, code: Option<&str>| {
            findings.push(Finding {
                category: CATEGORY,
                severity,
                path: page.path.clone(),
                detail,
                proposed_fix: Some(fix),
                paths: Vec::new(),
                meta: code.map(|code| J::obj([("code", J::str(code))])),
                decided_by: decided_by.clone(),
            });
        };
        broken(corpus, page, &mut add)?;
        told(page, config, registered, &mut add)?;
    }
    Ok(Outcome::from(findings))
}

type Add<'a> = dyn FnMut(&'static str, String, String, Option<&str>) + 'a;

/// What the strict parse refuses. It reads the page's own header once more: the fields of the corpus cannot tell a
/// header that holds nothing from one that does not parse.
fn broken(corpus: &Corpus, page: &Page, add: &mut Add) -> Result<(), Reason> {
    let text = if page.revision == 0 { corpus.loader.file(&page.path)? } else { corpus.loader.stored(&page.path)? };
    let Some(front) = text.ok_or(Reason::PageUnported)?.front else { return Ok(()) };
    let header = header::read(&front, &|| corpus.control.stop_reason().is_none())?;
    let Some(problem) = header.problem else { return Ok(()) };
    let present = corpus.reader.state.names.identity_keys.iter().any(|key| header.front.get(key).is_some());
    let detail = if !header.valid {
        format!(
            "The frontmatter does not parse ({problem}), so the page holds no fields and no identity. Writes to other \
             pages go on without it; writes to it are refused."
        )
    } else if present {
        format!(
            "The frontmatter does not parse strictly ({problem}) and the page holds an identity, so every governed write \
             is refused until that line is fixed."
        )
    } else {
        format!(
            "The frontmatter does not parse strictly ({problem}); reads keep the last copy of a repeated key. Writes to \
             other pages go on without it; writes to it are refused."
        )
    };
    let fix = "Fix that line of the frontmatter, for example by quoting a value that holds ': ' or by removing a repeated key.";
    add("error", detail, fix.to_owned(), None);
    Ok(())
}

/// What the fields say, in the order of Python's checks.
fn told(page: &Page, config: &Config, registered: &projects::Config, add: &mut Add) -> Result<(), Reason> {
    let front = &page.front;
    let Y::Map(entries) = front else { return Ok(()) };
    if let Some(field) = excluded(entries.iter().map(|(name, _)| name), config)? {
        let field = quoted(field)?;
        add("warn", format!("{field} is a schema-excluded frontmatter field."), format!("Remove the {field} frontmatter field."), None);
    }
    let Some(Y::Str(written)) = front.get(&config.type_field) else { return Ok(()) };
    let key = fold::casefold(read::py_strip(written)).ok_or(Reason::PageUnported)?;
    let kind = config.types.get(&key);
    if kind.is_some_and(|kind| kind.manifest) {
        manifest(front, config, add)?;
    }
    if kind.is_none() && !key.is_empty() {
        add(
            "warn",
            format!("Unregistered note type {} matches no note-type role.", quoted(written)?),
            "Inspect the note-types registry; use a registered type or propose a justified definition.".to_owned(),
            Some("unregistered_note_type"),
        );
    }
    if let (true, Some(Y::Str(status))) = (kind.is_some_and(|kind| kind.connectable), front.get(&config.status_field)) {
        if !read::py_strip(status).is_empty() && !config.statuses.contains(&token(status)?) {
            add(
                "warn",
                format!("Unregistered page status {} currently has class live.", quoted(status)?),
                "Inspect the statuses registry; reuse a meaning or propose a justified definition.".to_owned(),
                Some("unregistered_status"),
            );
        }
    }
    let missing: Vec<&String> =
        kind.iter().flat_map(|kind| &kind.required).filter(|field| !header::holds(front.get(field))).collect();
    if let Some(first) = missing.first() {
        let [before, between, after] = &config.call;
        let call = format!("{before}{}{between}{}{after}", quoted(&page.path)?, quoted(first)?);
        add(
            "warn",
            format!("{} page missing required frontmatter field(s): {}", quoted(written)?, quoted_all(missing.iter().copied())?),
            format!(
                "Add the missing field(s) with `{call}`. `_Schema/references/page-types.md` lists the required fields of \
                 each type."
            ),
            None,
        );
    }
    if let Some(tenant) = front.get("tenant").filter(|tenant| header::holds(Some(tenant))) {
        let mut named = BTreeSet::new();
        projects::names(front.get("project"), &mut named)?;
        projects::names(front.get("projects"), &mut named)?;
        if registered.tenant_scoped.is_disjoint(&named) {
            if timed(tenant) {
                return Err(Reason::PageUnported);
            }
            add(
                "warn",
                format!(
                    "`tenant: {}` set but none of the page's projects ({}) is declared `tenant_scoped` in the project \
                     registry.",
                    listed(&tenant.to_json())?,
                    quoted_all(&named)?
                ),
                "Either mark the project `tenant_scoped: true` in `_Schema/project-keys.yaml` (if it is tenant-scoped) or \
                 remove the `tenant:` field."
                    .to_owned(),
                None,
            );
        }
    }
    let plural = header::holds(front.get("projects"));
    if kind.is_some_and(|kind| kind.projects_only) && header::holds(front.get("project")) && !plural {
        add(
            "info",
            format!("{written} page uses singular `project:` instead of plural `projects:` (the convention for cross-project patterns)."),
            "Rename to `projects: [<key>]` (plural list form) via `set_frontmatter_field`.".to_owned(),
            None,
        );
    }
    Ok(())
}

/// `vault.first_excluded_field`.
fn excluded<'n>(names: impl Iterator<Item = &'n String>, config: &Config) -> Result<Option<&'n String>, Reason> {
    for name in names {
        if config.excluded.contains(&fold::casefold(read::py_strip(name)).ok_or(Reason::PageUnported)?) {
            return Ok(Some(name));
        }
    }
    Ok(None)
}

/// `vault.excluded_field_in_collection_frontmatter`, and what the audit says of it.
fn manifest(front: &Y, config: &Config, add: &mut Add) -> Result<(), Reason> {
    let below = |value: Option<&Y>, name: &str| match value {
        Some(map @ Y::Map(_)) => map.get(name).cloned(),
        _ => None,
    };
    let fields = below(front.get("item_schema"), "fields");
    if let Some(Y::Map(entries)) = &fields {
        if let Some(field) = excluded(entries.iter().map(|(name, _)| name), config)? {
            let field = quoted(field)?;
            add(
                "warn",
                format!("Collection item_schema.fields declares schema-excluded field {field}."),
                format!("Delete {field} from every item first, then revise the collection manifest to remove the field declaration."),
                None,
            );
            return Ok(());
        }
    }
    let storage = front.get("storage");
    if below(storage, "strategy") != Some(Y::Str("markdown-log".to_owned())) {
        return Ok(());
    }
    let note = below(below(storage, "item_heading").as_ref(), "note");
    if let Some(Y::Str(field)) = below(note.as_ref(), "field") {
        if excluded([&field].into_iter(), config)?.is_some() {
            let field = quoted(&field)?;
            add(
                "warn",
                format!("Collection Markdown-log note field declares schema-excluded field {field}."),
                format!(
                    "Delete {field} from every item, then migrate to a new collection whose note field uses a permitted \
                     name — the storage descriptor is immutable, so revise cannot remove it."
                ),
                None,
            );
        }
    }
    Ok(())
}

/// Whether Python writes the value, or a part of it, as a date.
fn timed(value: &Y) -> bool {
    match value {
        Y::Time(_) => true,
        Y::Seq(items) => items.iter().any(timed),
        Y::Map(entries) => entries.iter().any(|(_, item)| timed(item)),
        _ => false,
    }
}

/// `vocabulary.registry.token`: a text with its case folded and its runs of other characters as one dash.
pub fn token(text: &str) -> Result<String, Reason> {
    let folded = fold::casefold(read::py_strip(text)).ok_or(Reason::PageUnported)?;
    let words = folded.split(|c: char| !c.is_ascii_lowercase() && !c.is_ascii_digit()).filter(|word| !word.is_empty());
    Ok(words.collect::<Vec<_>>().join("-"))
}
