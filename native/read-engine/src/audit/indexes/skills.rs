//! What the owner may want to change about the skills of the vault (`skill_findings.check`).
//!
//! The catalogue says which pages are skills, and each live one is read again. Whether a header holds a credential is
//! Python's to say: the engine passes only a header in which none of the scrubber's patterns could begin.

use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::path::Path;

use regex::Regex;
use rusqlite::OptionalExtension;
use serde::Deserialize;

use super::copies::grouped;
use super::Frame;
use crate::audit::corpus::Corpus;
use crate::audit::finding::{Finding, Outcome};
use crate::dataset::rows::repr;
use crate::fold;
use crate::json::J;
use crate::protocol::Reason;
use crate::read::{plain_file, present, py_strip, reserved, served_path};
use crate::review::page::Text;
use crate::skill;
use crate::skill_files;
use crate::yaml::{self, Y};

const CATEGORY: &str = "skill_findings";

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// The catalogue's file, its schema and the mark of a finished fold.
    sidecar: String,
    schema: i64,
    built: String,
    /// The class of a status that leaves a skill on.
    live: String,
    /// `PER_KIND`, `_SHOWN` and `_TARGET_CHARS`.
    per_kind: usize,
    shown: usize,
    target_chars: usize,
    name_chars: usize,
    description_chars: usize,
    files: skill_files::Rules,
    /// `SERVED_MAX_FILES` and `SERVED_MAX_BYTES`.
    served_files: usize,
    served_bytes: i64,
    limits: Limits,
    scrubber: Scrubber,
}

/// `claude_skill_limits.ClientLimits`.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Limits {
    skills_per_server: usize,
    text_file_bytes: i64,
    skill_bytes: i64,
    unscanned_suffixes: Vec<String>,
    lock_file_estimate: String,
    dependency_lock_files: Vec<String>,
    blocked_text_folders: Vec<String>,
    core_body_lines: usize,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Scrubber {
    /// One of these stands in each text that a credential pattern matches, in lower case.
    anchors: Vec<String>,
    /// The shortest run of letters and digits that can be a bare credential.
    shortest: usize,
}

/// A live skill as its page says it is.
struct Skill {
    path: String,
    name: String,
    /// The name as the header writes it.
    written: String,
    description: usize,
    header: String,
    body: String,
    size: i64,
}

fn warn(path: &str, detail: String, fix: &str, meta: Vec<(&str, J)>) -> Finding {
    Finding {
        category: CATEGORY,
        severity: "warn",
        path: path.to_owned(),
        detail,
        proposed_fix: Some(fix.to_owned()),
        meta: Some(J::obj(meta)),
        ..Finding::default()
    }
}

fn first(text: &str, chars: usize) -> String {
    text.chars().take(chars).collect()
}

pub fn check(corpus: &Corpus, state: &Frame, _wanted: &BTreeSet<String>) -> Result<Outcome, Reason> {
    let rules = &state.indexes.skills;
    let file = Path::new(&state.indexes.files.catalogue);
    if !corpus.window.granted(file) {
        // Python says `unknown` of a vault without a catalogue.
        present(Path::new(&rules.sidecar))?;
        return Err(Reason::IndexMissing);
    }
    let rows = rows(corpus, rules, file)?;
    let live_class = |class: &Option<String>| class.as_ref().is_none_or(|class| *class == rules.live);
    let mut missing = Vec::new();
    let mut live = Vec::new();
    let mut hidden = Vec::new();
    let mut classes = HashMap::new();
    for (path, name, class) in rows {
        corpus.control.stop_reason().map_or(Ok(()), Err)?;
        if name.is_empty() {
            missing.push(unnamed(corpus, &path)?);
            continue;
        }
        classes.insert(path.clone(), live_class(&class));
        if live_class(&class) {
            live.push(read(corpus, path, &name)?);
        } else {
            hidden.push(path);
        }
    }
    let mut by_name: BTreeMap<&str, Vec<&Skill>> = BTreeMap::new();
    for skill in &live {
        by_name.entry(&skill.name).or_default().push(skill);
    }
    let mut kinds = vec![("missing_fields", missing), ("duplicate_name", duplicates(rules, &by_name)?)];
    kinds.push(("long_description", long_descriptions(rules, &live)));
    kinds.push(("long_core", long_cores(rules, &live)));
    kinds.extend(folders(corpus, rules, &live, &by_name)?);
    kinds.push(("broken_link", links(corpus, rules, &live, &classes)?));

    let mut findings = Vec::new();
    let mut complete = true;
    for (kind, mut found) in kinds {
        let left = found.split_off(found.len().min(rules.per_kind));
        findings.extend(found);
        if let Some(next) = left.first() {
            complete = false;
            findings.push(Finding {
                category: CATEGORY,
                severity: "info",
                path: next.path.clone(),
                detail: format!("{} more {kind} findings are not listed.", left.len()),
                meta: Some(J::obj([
                    ("class", J::str("omitted")),
                    ("kind", J::str(kind)),
                    ("omitted", J::Int(left.len() as i64)),
                ])),
                decided_by: left.iter().map(|finding| finding.path.clone()).collect(),
                ..Finding::default()
            });
        }
    }
    let mut metadata = vec![("skill_scan_estimate", J::str(&rules.limits.lock_file_estimate))];
    if !hidden.is_empty() {
        metadata.push(("switched_off_skills", switched_off(rules, &hidden)));
        corpus.counted.borrow_mut().extend(hidden);
    }
    let coverage = J::str(if complete { "complete" } else { "partial" });
    Ok(Outcome { findings, coverage: vec![(CATEGORY, coverage)], metadata })
}

type Row = (String, String, Option<String>);

/// `skill_file_rows` of a catalogue that a whole fold finished and that no page waits for.
fn rows(corpus: &Corpus, rules: &Rules, file: &Path) -> Result<Vec<Row>, Reason> {
    let failed = corpus.reader.fail(Reason::StoreError);
    let conn = corpus.window.opened(file)?;
    let one = |sql: &str| conn.query_row(sql, [], |row| row.get::<_, rusqlite::types::Value>(0)).optional();
    let schema = one("SELECT CAST(value AS INTEGER) FROM meta WHERE key = 'schema_version'").map_err(&failed)?;
    if schema != Some(rusqlite::types::Value::Integer(rules.schema)) {
        return Err(Reason::RowsOutdated);
    }
    let built = one("SELECT value FROM catalogue_meta WHERE key = 'built'").map_err(&failed)?;
    if built != Some(rusqlite::types::Value::Text(rules.built.clone())) {
        return Err(Reason::IndexMissing);
    }
    let waiting: bool =
        conn.query_row("SELECT EXISTS (SELECT 1 FROM pending)", [], |row| row.get(0)).map_err(&failed)?;
    if waiting {
        return Err(Reason::EntriesBehind);
    }
    let sql = "SELECT path, skill, lifecycle_class FROM entries WHERE path GLOB ?1 ORDER BY path";
    let mut rows = conn.prepare(sql).map_err(&failed)?;
    let rows = rows.query_map([format!("*/{}", skill::FILE)], |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)));
    let rows: Vec<Row> = rows.and_then(Iterator::collect).map_err(&failed)?;
    let vault = &corpus.reader.state.vault;
    let mut kept = Vec::with_capacity(rows.len());
    for row in rows {
        // `vault_skills.is_skill_file`: captured text is no instruction.
        let below = row.0.strip_prefix(&vault.managed_prefix).ok_or(Reason::PageUnported)?;
        let top = fold::casefold(below.split('/').next().unwrap_or(below)).ok_or(Reason::PageUnported)?;
        if vault.append_only.iter().any(|name| fold::casefold(name).as_ref() == Some(&top)) {
            continue;
        }
        if corpus.loader.silence.covers(&row.0) {
            return Err(Reason::Replaced);
        }
        kept.push(row);
    }
    Ok(kept)
}

/// The header of a stored page, its text and its size.
fn page(corpus: &Corpus, path: &str) -> Result<(Text, Y, i64), Reason> {
    let (body, revision) = corpus.loader.row(path)?.ok_or(Reason::EntryMissing)?;
    let size = body.len() as i64;
    let text = Text::of(body, revision).ok_or(Reason::PageUnported)?;
    let front = match &text.front {
        Some(front) => yaml::parse(front).map_err(|_| Reason::PageUnported)?,
        None => Y::Map(Vec::new()),
    };
    Ok((text, front, size))
}

/// A page of the name that names or describes no skill.
fn unnamed(corpus: &Corpus, path: &str) -> Result<Finding, Reason> {
    let (_, front, _) = page(corpus, path)?;
    if skill::name(&front)?.is_some() {
        return Err(Reason::SkillsBehind);
    }
    Ok(warn(
        path,
        "This SKILL.md page has no text name and text description in its frontmatter, so it is no skill and no turn \
         offers it."
            .to_owned(),
        "Give the page a text name and a text description in its frontmatter.",
        vec![("class", J::str("missing_fields"))],
    ))
}

fn read(corpus: &Corpus, path: String, name: &str) -> Result<Skill, Reason> {
    let (text, front, size) = page(corpus, &path)?;
    if skill::name(&front)?.as_deref() != Some(name) {
        return Err(Reason::SkillsBehind);
    }
    let (Some(Y::Str(written)), Some(Y::Str(description))) = (front.get("name"), front.get("description")) else {
        return Err(Reason::SkillsBehind);
    };
    json_safe(&front)?;
    Ok(Skill {
        path,
        name: name.to_owned(),
        written: written.clone(),
        description: py_strip(description).chars().count(),
        header: text.front.unwrap_or_default(),
        body: text.body,
        size,
    })
}

/// Whether each value of a header has the same text in JSON whatever writes it. The rest is Python's.
fn json_safe(value: &Y) -> Result<(), Reason> {
    match value {
        Y::Float(_) => Err(Reason::PageUnported),
        Y::Seq(items) => items.iter().try_for_each(json_safe),
        Y::Map(entries) => entries.iter().try_for_each(|(key, value)| {
            if key.len() > 1000 { Err(Reason::PageUnported) } else { json_safe(value) }
        }),
        _ => Ok(()),
    }
}

fn duplicates(rules: &Rules, by_name: &BTreeMap<&str, Vec<&Skill>>) -> Result<Vec<Finding>, Reason> {
    let mut found = Vec::new();
    for (name, skills) in by_name.iter().filter(|(_, skills)| skills.len() > 1) {
        let paths: Vec<String> = skills.iter().map(|skill| skill.path.clone()).collect();
        let count = paths.len();
        let mut finding = warn(
            &paths[0],
            format!("{count} live skills share the name {}, so a turn cannot tell them apart.", repr(&J::str(*name))?),
            "Give each skill its own name, or switch one of them off by its status.",
            vec![("class", J::str("duplicate_name")), ("name", J::str(*name)), ("count", J::Int(count as i64))],
        );
        finding.paths = paths.iter().take(rules.shown).cloned().collect();
        finding.decided_by = paths;
        found.push(finding);
    }
    Ok(found)
}

fn long_descriptions(rules: &Rules, live: &[Skill]) -> Vec<Finding> {
    let most = grouped(rules.description_chars);
    let long = live.iter().filter(|skill| skill.description > rules.description_chars);
    long.map(|skill| {
        warn(
            &skill.path,
            format!(
                "The skill's description has {} characters, more than the Agent Skills format's {most}, so recall offers \
                 only its first {most}.",
                grouped(skill.description)
            ),
            "Shorten the description to what the skill does and when to use it, and move the rest into its steps.",
            vec![("class", J::str("long_description")), ("chars", J::Int(skill.description as i64))],
        )
    })
    .collect()
}

/// `len(text.splitlines())`.
fn line_count(text: &str) -> usize {
    let ends = |c: char| matches!(c, '\n' | '\r' | '\u{b}' | '\u{c}' | '\u{1c}'..='\u{1e}' | '\u{85}' | '\u{2028}' | '\u{2029}');
    let whole = text.matches(ends).count() - text.matches("\r\n").count();
    whole + usize::from(!text.is_empty() && !text.ends_with(ends))
}

fn long_cores(rules: &Rules, live: &[Skill]) -> Vec<Finding> {
    let limit = rules.limits.core_body_lines;
    let counted = live.iter().map(|skill| (skill, line_count(&skill.body))).filter(|(_, lines)| *lines > limit);
    counted
        .map(|(skill, lines)| {
            warn(
                &skill.path,
                format!(
                    "The skill's page has {} lines, more than the {} the Agent Skills authoring guidance advises, so an \
                     agent reads all of them each time it uses the skill.",
                    grouped(lines),
                    grouped(limit)
                ),
                "Keep the steps every use needs in the page, move each section into its own file in the skill's \
                 references/ folder, and link each file from the page. The core skill's references/skill-authoring.md \
                 says how.",
                vec![
                    ("class", J::str("long_core")),
                    ("lines", J::Int(lines as i64)),
                    ("limit", J::Int(limit as i64)),
                ],
            )
        })
        .collect()
}

impl Rules {
    /// `vault_skills.name_fits_format`.
    fn fits(&self, name: &str) -> bool {
        let part = |part: &str| !part.is_empty() && part.bytes().all(|c| c.is_ascii_lowercase() || c.is_ascii_digit());
        name.len() <= self.name_chars && name.split('-').all(part)
    }

    fn invalid(&self, path: &str, name: &str) -> Result<Finding, Reason> {
        let shown = J::str(first(name, self.target_chars));
        Ok(warn(
            path,
            format!(
                "The skill name {} is outside the Agent Skills format, so a client that lists skills does not show it. \
                 Recall and read_page still offer it.",
                repr(&shown)?
            ),
            &format!(
                "Name it with 1 to {} lowercase letters, digits and single hyphens, such as plan-a-trip.",
                self.name_chars
            ),
            vec![("class", J::str("invalid_name")), ("name", shown)],
        ))
    }
}

impl Scrubber {
    /// Whether no credential pattern can match in the header, nor in the forms of it that Python scrubs too: written
    /// again as JSON and as YAML, without its line ends, and with a plus sign as a space. An escape could spell any
    /// character, so a header with one is not passed.
    fn passes(&self, header: &str) -> bool {
        if header.len() > 16 * 1024 || header.contains(['\\', '%']) {
            return false;
        }
        let lower = header.to_lowercase();
        let joined: String = lower.chars().filter(|c| !matches!(c, '\t' | '\r' | '\n')).collect();
        let folded = lower.split_whitespace().collect::<Vec<_>>().join(" ");
        let forms = [lower.replace('+', " "), joined.replace('+', " "), lower, joined, folded];
        if forms.iter().any(|form| self.anchors.iter().any(|anchor| form.contains(anchor.as_str()))) {
            return false;
        }
        // An escape that Python writes can add a few letters to a run.
        let shortest = self.shortest.saturating_sub(8);
        let joined: String = header.chars().filter(|c| !matches!(c, '\t' | '\r' | '\n')).collect();
        let opaque = |run: &str| {
            run.len() >= shortest
                && run.contains(|c: char| c.is_ascii_uppercase())
                && run.contains(|c: char| c.is_ascii_digit())
        };
        ![header, &joined].iter().any(|text| text.split(|c: char| !c.is_ascii_alphanumeric() && c != '+').any(opaque))
    }
}

/// `_folder_limits`: what keeps a skill out of a client's list.
fn folders(
    corpus: &Corpus, rules: &Rules, live: &[Skill], by_name: &BTreeMap<&str, Vec<&Skill>>,
) -> Result<Vec<(&'static str, Vec<Finding>)>, Reason> {
    let (mut large, mut client, mut invalid, mut listable) = (Vec::new(), Vec::new(), Vec::new(), Vec::new());
    for skill in live.iter().filter(|skill| !rules.fits(&skill.name)) {
        invalid.push(rules.invalid(&skill.path, &skill.name)?);
    }
    for skill in live.iter().filter(|skill| rules.fits(&skill.name) && by_name[skill.name.as_str()].len() == 1) {
        corpus.control.stop_reason().map_or(Ok(()), Err)?;
        let Some(files) = files(corpus, rules, &skill.path)? else {
            large.push(warn(
                &skill.path,
                format!(
                    "The skill's folder passes the skills extension's limits of {} files, SKILL.md included, and {} MiB, \
                     so a client that lists skills over MCP does not show it. Recall and read_page still offer it.",
                    rules.served_files,
                    rules.served_bytes / (1024 * 1024)
                ),
                "Move the files the skill does not need out of its folder.",
                vec![("class", J::str("large_folder"))],
            ));
            continue;
        };
        if !rules.scrubber.passes(&skill.header) {
            return Err(Reason::PageUnported);
        }
        if !rules.fits(&skill.written) {
            invalid.push(rules.invalid(&skill.path, &skill.written)?);
            continue;
        }
        rules.limits.judge(rules, skill, &files, &mut client)?;
        listable.push(skill.path.clone());
    }
    let most = rules.limits.skills_per_server;
    if listable.len() > most {
        let mut finding = warn(
            &listable[most],
            format!(
                "Inspection estimates that {} skills can appear in the client's list. A Claude client lists up to {most} \
                 skills per server. Recall and read_page still offer them.",
                listable.len()
            ),
            "Switch skills off by their status, or serve some of them from another server.",
            vec![("class", J::str("client_limit")), ("limit", J::str("skills_per_server"))],
        );
        finding.decided_by = listable;
        client.insert(0, finding);
    }
    Ok(vec![("large_folder", large), ("client_limit", client), ("invalid_name", invalid)])
}

/// A file of a skill's folder: its path there, its size, and whether it is text.
struct Beside {
    path: String,
    size: i64,
    text: bool,
}

/// `release_folders` for one skill. None for a folder past the limits.
fn files(corpus: &Corpus, rules: &Rules, page: &str) -> Result<Option<Vec<Beside>>, Reason> {
    let (reader, state) = (corpus.reader, corpus.reader.state);
    let folder = page.rsplit_once('/').map_or("", |(folder, _)| folder);
    let below = folder.strip_prefix(&state.vault.managed_prefix).ok_or(Reason::PageUnported)?;
    let stored = reader.below(folder)?;
    // The listing of a folder with another skill below it does not say whether it is whole.
    if stored.keys().any(|path| path != skill::FILE && skill::is_file(path)) {
        return Err(Reason::PageUnported);
    }
    if stored.keys().any(|path| corpus.loader.silence.covers(&format!("{folder}/{path}"))) {
        return Err(Reason::Replaced);
    }
    let head = |path: &str, bytes: usize| {
        let sql = "SELECT substr(body, 1, ?2) FROM store_pages WHERE path = ?1";
        reader.conn.query_row(sql, (path, bytes as i64), |row| row.get(0)).map_err(reader.fail(Reason::StoreError))
    };
    let listed = skill_files::list(
        &rules.files, Path::new(&state.vault.root), page, &stored, &|name| plain_file(name, state), &head,
        &|| corpus.control.stop_reason(),
    )?;
    if listed.files.iter().any(|(path, _)| reserved(path, &format!("{below}/{}", &path[folder.len() + 1..]), state)) {
        return Err(Reason::PageUnported);
    }
    let mut files = Vec::new();
    for (name, value) in listed.fields {
        match (name.as_str(), value) {
            ("files", J::Arr(items)) => {
                for item in items {
                    let (Some(J::Str(path)), Some(J::Int(size))) = (item.get("path"), item.get("size")) else {
                        return Err(Reason::PageUnported);
                    };
                    files.push(Beside { path: path.clone(), size: *size, text: item.get("binary").is_none() });
                }
            }
            // The rest says what was left out.
            _ => return Ok(None),
        }
    }
    let whole = files.iter().map(|file| file.size).sum::<i64>() <= rules.served_bytes;
    Ok(whole.then_some(files))
}

/// `_size_text`.
fn size_text(bytes: i64) -> String {
    if bytes >= 1000 { format!("{} KB", bytes / 1000) } else { format!("{bytes} bytes") }
}

impl Limits {
    /// `_client_findings`.
    fn judge(&self, rules: &Rules, skill: &Skill, files: &[Beside], out: &mut Vec<Finding>) -> Result<(), Reason> {
        const SCANNED: &str = "a scanned connector, such as a Directory connector on claude.ai, refuses the skill, while a \
            server added with `claude mcp add` loads it. Recall and read_page still offer it.";
        let folded = |text: &str| fold::casefold(text).ok_or(Reason::PageUnported);
        let (mut over, mut refused, mut scanned) = (Vec::new(), Vec::new(), skill.size);
        if skill.size > self.text_file_bytes {
            over.push(skill::FILE.to_owned());
        }
        for file in files {
            let (folders, name) = file.path.rsplit_once('/').unwrap_or(("", &file.path));
            let name = folded(name)?;
            let suffix = format!(".{}", name.rsplit('.').next().unwrap_or(&name));
            if self.unscanned_suffixes.contains(&suffix) || self.dependency_lock_files.contains(&name) {
                continue;
            }
            let mut blocked = false;
            for folder in folders.split('/') {
                blocked |= self.blocked_text_folders.contains(&folded(folder)?);
            }
            if blocked || !file.text {
                refused.push(file.path.clone());
                continue;
            }
            scanned += file.size;
            if file.size > self.text_file_bytes {
                over.push(file.path.clone());
            }
        }
        let mut tell = |limit: &str, detail: String, fix: &str, paths: Vec<String>| {
            let meta = vec![("class", J::str("client_limit")), ("limit", J::str(limit))];
            let paths = paths.into_iter().take(rules.shown).collect();
            out.push(Finding { severity: "info", paths, ..warn(&skill.path, detail, fix, meta) });
        };
        if !over.is_empty() {
            let detail = format!(
                "{} of the skill's files {} more than {} of text, a limit a scanned connector sets per text file, so \
                 {SCANNED}",
                over.len(),
                if over.len() == 1 { "has" } else { "have" },
                size_text(self.text_file_bytes)
            );
            tell("text_file", detail, "Split the file, or move it out of the skill's folder.", over);
        }
        if scanned > self.skill_bytes {
            let detail = format!(
                "The skill's scanned files total more than {}, a limit a scanned connector sets per skill, so {SCANNED}",
                size_text(self.skill_bytes)
            );
            tell("skill_bytes", detail, "Move the files the skill does not need out of its folder.", Vec::new());
        }
        if !refused.is_empty() {
            let detail = format!(
                "The skill holds {} {} a scanned connector refuses — an archive or another binary, or text in a folder \
                 such as `dist/` — so {SCANNED}",
                refused.len(),
                if refused.len() == 1 { "file" } else { "files" }
            );
            let fix = "Move the files the skill does not need out of its folder, or serve them another way.";
            tell("unsupported_file", detail, fix, refused);
        }
        Ok(())
    }
}

/// `_broken_links`, for links that name a stored page by its path. Only Python knows what another one names.
fn links(corpus: &Corpus, rules: &Rules, live: &[Skill], on: &HashMap<String, bool>) -> Result<Vec<Finding>, Reason> {
    let link = Regex::new(r"\[\[([^\]\|\n]+?)(?:\|[^\]\n]*)?\]\]").map_err(|_| Reason::BadFrame)?;
    let state = corpus.reader.state;
    let file = skill::FILE.trim_end_matches(".md");
    let mut found = Vec::new();
    for skill in live.iter().filter(|skill| skill.body.contains("[[") && skill.body.contains(file)) {
        // Python looks past the text of a code block.
        if skill.body.contains('`') || skill.body.contains("~~~") {
            return Err(Reason::PageUnported);
        }
        let mut seen = BTreeSet::new();
        for target in link.captures_iter(&skill.body) {
            let target = target[1].split('#').next().unwrap_or_default();
            let target = py_strip(target);
            let leaf = target.rsplit('/').next().unwrap_or(target);
            if leaf.strip_suffix(".md").unwrap_or(leaf) != file || !seen.insert(target.to_owned()) {
                continue;
            }
            if target.contains(['[', '\\', '%']) || !target.contains('/') {
                return Err(Reason::NameUnresolved);
            }
            let whole = if target.ends_with(".md") { target.to_owned() } else { format!("{target}.md") };
            let prefix = &state.vault.managed_prefix;
            let path = if whole.starts_with(prefix.as_str()) { whole } else { format!("{prefix}{whole}") };
            if !served_path(&path, state) || corpus.loader.row(&path)?.is_none() {
                return Err(Reason::NameUnresolved);
            }
            if on.get(&path) != Some(&false) {
                continue;
            }
            let shown = first(target, rules.target_chars);
            let mut finding = warn(
                &skill.path,
                format!("A step links [[{shown}]], which is a skill that is switched off."),
                "Link a live skill, or switch the linked skill back on.",
                vec![("class", J::str("broken_link")), ("target", J::Str(shown)), ("cause", J::str("switched_off"))],
            );
            finding.decided_by.push(path);
            found.push(finding);
        }
    }
    Ok(found)
}

/// `_switched_off`.
fn switched_off(rules: &Rules, paths: &[String]) -> J {
    let count = paths.len();
    let shown = &paths[..count.min(rules.shown)];
    let (told, undo) = if count == 1 {
        (
            "1 skill is switched off by status, so no turn offers it. ".to_owned(),
            "To offer it again, give it a live status or remove its status.",
        )
    } else {
        (
            format!("{count} skills are switched off by status, so no turn offers them. "),
            "To offer one again, give it a live status or remove its status.",
        )
    };
    let cut =
        if count > shown.len() { format!(" The first {} of {count} paths are listed.", shown.len()) } else { String::new() };
    J::obj([
        ("count", J::Int(count as i64)),
        ("paths", J::Arr(shown.iter().map(J::str).collect())),
        ("detail", J::Str(format!("{told}This is information, not work to do. {undo}{cut}"))),
    ])
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_header_passes_only_where_no_credential_can_begin() {
        let scrubber = Scrubber { anchors: vec!["pass".to_owned() + "word", "eyj".to_owned()], shortest: 32 };
        for plain in ["name: plan-a-trip\ndescription: Plan it. Use it for trips.", "name: x\nwhen: 2026-01-02", &"a".repeat(80)] {
            assert!(scrubber.passes(plain), "{plain}");
        }
        let run = "aB3".repeat(8);
        let halves = format!("name: {}\n{}", &run[..12], &run[12..]);
        for unsure in ["x: Pass".to_owned() + "Word", "x: pass".to_owned() + "\nword", "a\\x41".to_owned(), "%41".to_owned(), run, halves] {
            assert!(!scrubber.passes(&unsure), "{unsure}");
        }
    }

    #[test]
    fn lines_are_counted_as_python_counts_them() {
        let told = ["", "a", "a\n", "a\r\nb", "\n\n", "a\u{2028}b\u{85}", "\r\r\n"].map(line_count);
        assert_eq!(told, [0, 1, 1, 2, 2, 2, 2]);
    }
}
