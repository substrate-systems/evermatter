//! The proposals that Python computes anew for each caller, from the names and the tags that pages share: another way to
//! link a page (`dreamer_families._alias_view`), a tag in several spellings (`_tag_view`), and a name that several pages
//! carry (`ambiguity`).

use std::collections::{BTreeMap, BTreeSet, HashMap};

use rusqlite::{Connection, OptionalExtension};
use serde::Deserialize;

use crate::fold;
use crate::json::J;
use crate::links;
use crate::protocol::Reason;
use crate::read::{self, Identity};
use crate::recall::{quoted, tokens};
use crate::search::links as targets;
use crate::search::rank::registry_token;
use crate::sha256;
use crate::store::Control;
use crate::yaml::{self, Y};

use super::serve::{worded, Proposal};
use super::Pages;

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// The kinds whose rows are computed here.
    pub alias: String,
    pub tag: String,
    /// How many pages one key can have, how many of them beside the subject an item keeps, and how many of its pieces of
    /// evidence its fingerprint covers.
    members: usize,
    others: usize,
    evidence: usize,
    /// The folder of the Sources, whose reference has a namespace of its own.
    sources: String,
    /// Whether a page of each shipped type is one that an alias may name.
    types: HashMap<String, bool>,
    /// Whether each status token of the shipped pack is a live one.
    statuses: HashMap<String, bool>,
    append_only: Vec<String>,
    /// Whether the vault left a managed folder, where a page keeps the tiers of two places.
    moved: bool,
    generated: Vec<String>,
    broad_endings: Vec<String>,
    broad_tags: Vec<String>,
    skill_file: String,
    /// How often a spelling is used, for one page and for more, and what stands between two spellings.
    uses: [String; 2],
    joint: String,
}

pub struct Names<'a> {
    pub rules: &'a Rules,
    /// The sidecar, in the transaction that the view was read in.
    pub members: &'a Connection,
    pub control: &'a Control,
}

/// The rows of one key by page.
type Members = BTreeMap<String, Vec<(String, String)>>;

/// A page's reference and title. Both stand without the page.
pub(super) struct Known {
    pub(super) reference: String,
    pub(super) title: J,
}

const NAMES: &str = "SELECT path, source, spelling FROM name_keys WHERE fold_key = ? ORDER BY path, source, spelling";
const REFERENCES: &str = "SELECT path, raw, raw_cf FROM name_refs WHERE fold_key = ? ORDER BY path, raw, raw_cf";
const TAGS: &str = "SELECT path, raw, '' FROM term_uses WHERE fold_key = ? ORDER BY path, raw";

/// The words of the warning by which Python tells a link that resolves to nothing from one that names several pages.
const NOTHING: &str = "does not resolve";

impl Names<'_> {
    /// `_alias_release`.
    pub fn alias(&self, row: Proposal, pages: &mut Pages) -> Result<Option<Proposal>, Reason> {
        if row.kind != self.rules.alias {
            return Err(Reason::NotPorted);
        }
        let key = &row.proposal_key;
        let names = self.members(NAMES, key, pages)?;
        let references = self.members(REFERENCES, key, pages)?;
        let all: BTreeSet<&String> = names.keys().chain(references.keys()).collect();
        if all.len() > self.rules.members || names.len() != 1 {
            return Ok(None);
        }
        let Some((subject, spellings)) = names.first_key_value() else { return Ok(None) };
        if !self.processed(subject)? || !self.governed(subject, pages)? {
            return Ok(None);
        }
        let of = |learned: bool| -> BTreeSet<&str> {
            spellings.iter().filter(|(source, _)| (source == "learned") == learned).map(|(_, spelling)| spelling.as_str()).collect()
        };
        let (resolving, learned) = (of(false), of(true));
        let mut referrers: Vec<(&str, BTreeSet<&str>)> = Vec::new();
        for (path, rows) in references.iter().filter(|(path, _)| *path != subject) {
            let raws: BTreeSet<&str> =
                rows.iter().filter(|(_, folded)| !resolving.contains(folded.as_str())).map(|(raw, _)| raw.as_str()).collect();
            if !raws.is_empty() {
                referrers.push((path, raws));
            }
        }
        let mut uses: BTreeMap<&str, i64> = BTreeMap::new();
        referrers.iter().flat_map(|(_, raws)| raws).for_each(|raw| *uses.entry(raw).or_default() += 1);
        let Some((spelling, _)) = uses.iter().min_by_key(|(raw, uses)| (-**uses, **raw)) else { return Ok(None) };
        let reason = if learned.contains(tokens::normalize(spelling)?.as_str()) { "learned_alias_referenced" } else { "variant_reference" };
        let links = referrers.iter().flat_map(|(path, raws)| raws.iter().map(|raw| pair(path, raw))).collect();
        let version = digest(vec![J::str(key.as_str()), J::str(reason), J::str(*spelling), J::Arr(links)]);
        let route = call(subject, vec![("kind", J::str("patch_frontmatter")), ("field", J::str("aliases"))]);
        let measures = J::obj([
            ("fold_key", J::str(key.as_str())),
            ("spelling", J::str(*spelling)),
            ("referrers", J::Int(referrers.len() as i64)),
        ]);
        let others = referrers.iter().filter_map(|(path, raws)| Some((*path, *raws.first()?))).collect();
        let subject = subject.clone();
        let changed = Changed { reason, version, route, measures, role: "referrer", spelling: None, others };
        self.released(&row, &subject, changed, pages).map(Some)
    }

    /// `_convention_release`: a row of another kind than the tags is served as it stands.
    pub fn convention(&self, row: Proposal, pages: &mut Pages) -> Result<Option<Proposal>, Reason> {
        if row.kind != self.rules.tag {
            return Ok(Some(row));
        }
        let key = &row.proposal_key;
        let members = self.members(TAGS, key, pages)?;
        if members.len() > self.rules.members {
            return Ok(None);
        }
        let raws = |rows: &[(String, String)]| -> BTreeSet<String> { rows.iter().map(|(raw, _)| raw.clone()).collect() };
        let members: BTreeMap<&String, BTreeSet<String>> = members.iter().map(|(path, rows)| (path, raws(rows))).collect();
        let mut counts: BTreeMap<&str, i64> = BTreeMap::new();
        members.values().flatten().for_each(|raw| *counts.entry(raw).or_default() += 1);
        let Some((minority, least)) = counts.iter().min_by_key(|(raw, count)| (**count, **raw)) else { return Ok(None) };
        if counts.len() < 2 || counts.values().max() <= Some(least) {
            return Ok(None);
        }
        let Some((subject, _)) = members.iter().find(|(_, raws)| raws.contains(*minority)) else { return Ok(None) };
        let others: Vec<(&str, &str)> = members
            .iter()
            .filter(|(path, _)| *path != subject)
            .filter_map(|(path, raws)| Some((path.as_str(), raws.iter().find(|raw| raw != minority)?.as_str())))
            .collect();
        if others.is_empty() {
            return Ok(None);
        }
        let used = members.iter().flat_map(|(path, raws)| raws.iter().map(|raw| pair(path, raw))).collect();
        let version = digest(vec![J::str(key.as_str()), J::Arr(used)]);
        let mut ordered: Vec<(&str, i64)> = counts.iter().map(|(raw, count)| (*raw, *count)).collect();
        ordered.sort_by_key(|(raw, count)| (-count, *raw));
        let why = ordered.iter().map(|(raw, count)| {
            worded(&self.rules.uses[usize::from(*count != 1)], &[("{spelling}", raw), ("{count}", &count.to_string())])
        });
        let measures = J::obj([("why", J::Str(why.collect::<Vec<_>>().join(&self.rules.joint)))]);
        let route = call(subject, vec![("kind", J::str("replace_tags"))]);
        let reason = "tag_spelling_variant";
        let changed = Changed { reason, version, route, measures, role: "member", spelling: Some(minority), others };
        self.released(&row, subject, changed, pages).map(Some)
    }

    /// `ambiguity`: the category of the finding, or None where the links of the key all name one page.
    pub fn ambiguity(&self, key: &str, pages: &mut Pages) -> Result<Option<&'static str>, Reason> {
        let names = self.members(NAMES, key, pages)?;
        if names.len() < 2 {
            return Ok(None);
        }
        let references = self.members(REFERENCES, key, pages)?;
        let all: BTreeSet<&String> = names.keys().chain(references.keys()).collect();
        if references.is_empty() || all.len() > self.rules.members {
            return Ok(None);
        }
        let mut titled = Vec::new();
        for (path, rows) in &names {
            let title = rows.iter().find(|(source, _)| source == "title").map(|(_, title)| title.as_str()).unwrap_or_default();
            let title = fold::title_key(title).ok_or(Reason::NameUnresolved)?;
            titled.push((path.as_str(), title));
        }
        let paths: Vec<String> = names.keys().cloned().collect();
        let raws: BTreeSet<&str> = references.values().flatten().map(|(raw, _)| raw.as_str()).collect();
        // Python looks for these words in a warning that also holds the link and the paths.
        if raws.iter().copied().chain(paths.iter().map(String::as_str)).any(|text| text.contains(NOTHING)) {
            return Err(Reason::NameUnresolved);
        }
        let mut category = None;
        for raw in raws {
            match self.resolved(raw, &titled, &paths, pages)? {
                1 => {}
                0 => category = Some("forward_reference"),
                _ => return Ok(Some("broken_wikilink")),
            }
        }
        Ok(category)
    }

    /// How many of the pages the bare name `raw` names, by the first step of `vault._normalize_wikilink` that finds any.
    fn resolved(&self, raw: &str, titled: &[(&str, String)], paths: &[String], pages: &Pages) -> Result<usize, Reason> {
        let reader = pages.loader.reader;
        let name = raw.trim_matches(fold::is_space);
        let name = name.strip_suffix(".md").unwrap_or(name).trim_matches(fold::is_space).trim_matches('/');
        if name.is_empty() || name.contains(['/', '\\', '[', ']', '|', '#']) {
            return Err(Reason::NameUnresolved);
        }
        let joined = format!("{}{name}", reader.state.vault.managed_prefix);
        // A page that was moved keeps its former path and name as claims, which come in between these steps.
        let claimed: bool = reader
            .conn
            .prepare_cached(
                "SELECT EXISTS(SELECT 1 FROM prior_paths WHERE prior_stem = ?1 \
                 OR prior_path IN (?1, ?2, ?1 || '.md', ?2 || '.md'))",
            )
            .and_then(|mut statement| statement.query_row([name, &joined], |row| row.get(0)))
            .map_err(reader.fail(Reason::StoreError))?;
        if claimed {
            return Err(Reason::NameUnresolved);
        }
        let bare = |path: &str| path.strip_suffix(".md").unwrap_or(path).to_owned();
        if paths.iter().any(|path| [name, &joined].contains(&bare(path).as_str())) {
            return Ok(1);
        }
        let stems = paths.iter().filter(|path| bare(path).rsplit('/').next() == Some(name)).count();
        if stems > 0 {
            return Ok(stems);
        }
        let key = fold::title_key(name).ok_or(Reason::NameUnresolved)?;
        let titles = titled.iter().filter(|(_, title)| !title.is_empty() && *title == key).count();
        if titles > 0 {
            return Ok(titles);
        }
        // Obsidian's own rule names one page or none.
        let near = targets::ending(paths, crate::shown::without_suffix(name)).ok_or(Reason::NameUnresolved)?;
        Ok(usize::from(near.len() == 1))
    }

    /// `DreamerStore.members`: the rows of the pages that the owner sees, of one page more than a key can have.
    fn members(&self, sql: &str, key: &str, pages: &mut Pages) -> Result<Members, Reason> {
        let failed = |_| self.control.refusal(Reason::StoreError);
        let mut statement = self.members.prepare_cached(sql).map_err(failed)?;
        let mut rows = statement.query([key]).map_err(failed)?;
        let mut members = Members::new();
        while let Some(row) = rows.next().map_err(failed)? {
            let (path, one, two): (String, String, String) =
                row.get(0).and_then(|path| Ok((path, row.get(1)?, row.get(2)?))).map_err(failed)?;
            if !members.contains_key(&path) {
                if pages.loader.silence.covers(&path) {
                    continue;
                }
                if members.len() > self.rules.members {
                    break;
                }
                pages.visible(&path)?;
            }
            members.entry(path).or_default().push((one, two));
        }
        Ok(members)
    }

    /// Whether the worker has a signature of the page (`Context.member_sig`).
    fn processed(&self, path: &str) -> Result<bool, Reason> {
        let seen = self.members.query_row("SELECT 1 FROM seen WHERE path = ?", [path], |_| Ok(())).optional();
        Ok(seen.map_err(|_| self.control.refusal(Reason::StoreError))?.is_some())
    }

    /// `activation.is_eligible_governed_page`: an active page of a type that an alias may name, and not a broad one.
    fn governed(&self, path: &str, pages: &Pages) -> Result<bool, Reason> {
        let rules = self.rules;
        let Some((front, _)) = parsed(path, pages)? else { return Ok(false) };
        let folded = |text: &str| fold::casefold(text).ok_or(Reason::PageUnported);
        let kind = match front.get("type") {
            Some(Y::Str(kind)) => folded(read::py_strip(kind))?,
            _ => String::new(),
        };
        // A type of the vault's own is one that only its registry knows.
        if kind.is_empty() || !*rules.types.get(&kind).ok_or(Reason::RegistrySkew)? {
            return Ok(false);
        }
        if rules.moved {
            return Err(Reason::VaultLayout);
        }
        let below = path.strip_prefix(&pages.loader.reader.state.vault.managed_prefix).unwrap_or(path);
        let (area, leaf) = (below.split('/').next().unwrap_or_default(), below.rsplit('/').next().unwrap_or_default());
        if rules.generated.contains(&folded(leaf)?) || rules.append_only.contains(&folded(area)?) {
            return Ok(false);
        }
        let stem = fold::lower(leaf.strip_suffix(".md").unwrap_or(leaf)).ok_or(Reason::PageUnported)?;
        if rules.broad_endings.iter().any(|ending| stem.ends_with(ending.as_str())) {
            return Ok(false);
        }
        if let Some(Y::Seq(tags)) = front.get("tags") {
            for tag in tags {
                let Y::Str(tag) = tag else { return Err(Reason::PageUnported) };
                let tag = folded(read::py_strip(tag))?;
                if rules.broad_tags.iter().any(|broad| broad == tag.trim_start_matches('#')) {
                    return Ok(false);
                }
            }
        }
        match front.get("status") {
            // A status that is no text, or a blank one, is live.
            Some(Y::Str(status)) if !read::py_strip(status).is_empty() => {
                // A status of the vault's own is one that only its registry knows.
                rules.statuses.get(&registry_token(status)?).copied().ok_or(Reason::RegistrySkew)
            }
            _ => Ok(true),
        }
    }

    /// `_member_entry`.
    pub(super) fn known(&self, path: &str, pages: &Pages) -> Result<Known, Reason> {
        let Some((front, body)) = parsed(path, pages)? else {
            return Ok(Known { reference: self.fallback(path), title: J::Null });
        };
        let reference = match read::identity(&front, &pages.loader.reader.state.names.identity_keys)? {
            Identity::Valid(id) => links::emitted(&format!("{}memory/{id}", links::SCHEMES[0])),
            Identity::Missing => self.fallback(path),
        };
        let titled = matches!(front.get("title"), Some(Y::Str(title)) if !read::py_strip(title).is_empty());
        // A page of a skill has the skill's name, and a comment in a title or a body can hold what Python leaves out.
        if !titled && (path.rsplit('/').next() == Some(self.rules.skill_file.as_str()) || body.contains("<!--")) {
            return Err(Reason::PageUnported);
        }
        let title = read::display_title(path, None, Some(&front), &body)?;
        if title.contains("<!--") {
            return Err(Reason::PageUnported);
        }
        Ok(Known { reference, title: J::Str(title) })
    }

    /// `relation_queue._fallback_ref`.
    fn fallback(&self, path: &str) -> String {
        let (space, path) = match path.starts_with(&self.rules.sources) {
            true => ("source/", path.strip_suffix(".md").unwrap_or(path)),
            false => ("vault/", path),
        };
        links::emitted(&format!("{}{space}{}", links::SCHEMES[0], quoted(path, "/")))
    }

    /// `_released`: the row with the view of this caller, whose fingerprint covers what the view shows.
    fn released(&self, row: &Proposal, subject: &str, view: Changed, pages: &Pages) -> Result<Proposal, Reason> {
        let own = self.known(subject, pages)?;
        let mut evidence = vec![(subject, entry(subject, "subject", &own, view.spelling), own.reference.clone())];
        for (path, spelling) in view.others.into_iter().take(self.rules.others) {
            let known = self.known(path, pages)?;
            evidence.push((path, entry(path, view.role, &known, Some(spelling)), known.reference));
        }
        evidence.sort_by_key(|(path, ..)| *path);
        let covered = evidence.iter().take(self.rules.evidence).map(|(.., reference)| links::stored(reference));
        let fingerprint = fingerprint(&row.family, &own.reference, &view.version, covered.collect());
        Ok(Proposal {
            id: row.id.clone(),
            family: row.family.clone(),
            kind: row.kind.clone(),
            subject_path: subject.to_owned(),
            subject_ref: own.reference,
            proposal_key: row.proposal_key.clone(),
            reference: row.reference.clone(),
            fingerprint,
            reason_code: view.reason.to_owned(),
            evidence: J::Arr(evidence.into_iter().map(|(_, entry, _)| entry).collect()),
            route: view.route,
            measures: view.measures,
        })
    }
}

/// What a view changes in its stored row.
struct Changed<'a> {
    reason: &'static str,
    version: String,
    route: J,
    measures: J,
    /// The role of the pages beside the subject.
    role: &'static str,
    /// The spelling that the subject uses, where the item shows one.
    spelling: Option<&'a str>,
    /// Each other page with the spelling that it uses.
    others: Vec<(&'a str, &'a str)>,
}

fn entry(path: &str, role: &str, known: &Known, spelling: Option<&str>) -> J {
    let mut entry = vec![
        ("path", J::str(path)),
        ("ref", J::str(known.reference.as_str())),
        ("role", J::str(role)),
        ("title", known.title.clone()),
    ];
    entry.extend(spelling.map(|spelling| ("spelling", J::str(spelling))));
    J::obj(entry)
}

fn pair(path: &str, raw: &str) -> J {
    J::Arr(vec![J::str(path), J::str(raw)])
}

fn call(path: &str, operation: Vec<(&str, J)>) -> J {
    J::obj([("tool", J::str("edit_note")), ("args", J::obj([("path", J::str(path)), ("operation", J::obj(operation))]))])
}

/// The front matter and the body of a stored page. None for one that is gone.
pub(super) fn parsed(path: &str, pages: &Pages) -> Result<Option<(Y, String)>, Reason> {
    let Some(text) = pages.loader.stored(path)? else { return Ok(None) };
    let front = match text.front.as_deref() {
        None => Y::Map(Vec::new()),
        Some(front) => match yaml::parse(front).map_err(|_| Reason::PageUnported)? {
            Y::Null => Y::Map(Vec::new()),
            front @ Y::Map(_) => front,
            _ => return Err(Reason::PageUnported),
        },
    };
    Ok(Some((front, text.body)))
}

/// `review_state_digest`.
fn digest(parts: Vec<J>) -> String {
    let mut text = J::Arr(parts).canonical();
    text = sha256::hex_digest(text.as_bytes());
    text.truncate(16);
    text
}

/// `review_state.fingerprint` for the one reason of a proposal.
pub(super) fn fingerprint(family: &str, target: &str, version: &str, mut related: Vec<String>) -> String {
    related.sort();
    let reason = J::obj([("category", J::str(family)), ("related_paths", J::Arr(Vec::new())), ("version", J::str(version))]);
    let payload = J::obj([
        ("categories", J::Arr(vec![J::str(family)])),
        ("reasons", J::Arr(vec![reason])),
        ("related_refs", J::Arr(related.into_iter().map(J::Str).collect())),
        ("target_ref", J::Str(links::stored(target))),
    ]);
    let mut digest = sha256::hex_digest(crate::page::ascii(&payload.canonical()).as_bytes());
    digest.truncate(24);
    digest
}
