//! What a search reads of the pages it ranks and shows: the facts and the text in the catalogue's ranking row,
//! and the stored bytes of a page that becomes a hit.
//!
//! Python ranks and shows pages, so these rows are keyed by path. One request reads each page at most once.

use std::borrow::Cow;
use std::cell::{OnceCell, RefCell};
use std::collections::{HashMap, HashSet};
use std::path::Path;
use std::rc::Rc;

use rusqlite::OptionalExtension;
use serde::Deserialize;
use serde_json::Value;

use crate::fold;
use crate::held;
use crate::protocol::Reason;
use crate::read::{self, Identity, Reader};
use crate::records::header_value;
use crate::sha256;
use crate::silence::Silence;
use crate::yaml::{self, Mode, Y};

use super::behind::Behind;
use super::excerpt::Text;
use super::passage::Passages;
use super::query::space;
use super::rank::{self, Facts};

/// How the worker names the pages that this port must tell apart.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    /// `find_corpus.NAVIGATION_BASENAMES`: generated lists that are never a hit.
    navigation: HashSet<String>,
    /// The folder of the captured Sources (`vault.in_append_only_tree`), lower-case.
    sources: String,
    /// `vault.APPEND_ONLY_KB_SUBPATHS`, lower-case: captured text in them is no skill.
    append_only: Vec<String>,
    /// `vault_skills.SKILL_FILE`, and the type that a skill page without one shows (`vault_skills.implied_type`).
    skill_file: String,
    skill_type: String,
    /// `dataset_values._CARD_SUFFIXES`: pages that stand for a data file.
    card_suffixes: Vec<String>,
    /// The name of the file that describes a collection.
    manifest: String,
    /// `collection_profiles.PROFILES`: the profiles whose collections recall may return.
    profiles: HashSet<String>,
    /// Keys whose presence makes a hit read by a rule that this port does not have.
    pub refuse_keys: Vec<String>,
    /// `ocr_facts.INCOMPLETE_MARK`: stands in the front matter of a page whose file was not read to its end. A label
    /// says so (`picture_terms.label`), by a rule that this port does not have.
    stopped: String,
}

/// The part of `pages.ranking_json` that this port reads (`find_types.RankingPage`).
#[derive(Deserialize)]
struct Row {
    page_type: Option<String>,
    media_type: Option<String>,
    media_file: Option<String>,
    frame_ts: Option<f64>,
    part_of: Option<String>,
    superseded_by: Vec<String>,
    title: String,
    title_norm: String,
    body_norm: String,
    stem_set: HashSet<String>,
    outbound_targets: Vec<String>,
    updated: String,
}

/// A page's text and facts, as the ranking row holds them.
pub struct Page {
    pub title: String,
    pub page_type: Option<String>,
    pub updated: String,
    pub stems: HashSet<String>,
    pub title_norm: String,
    pub body_norm: String,
    pub media_type: Option<String>,
    pub media_file: Option<String>,
    /// The page holds a further part of a long extraction.
    pub part: bool,
    /// What the body links, as written.
    pub links: Vec<String>,
    /// The pages that replace this one, as its front matter links them.
    pub superseded_by: Vec<String>,
    /// Where the picture stands in its video, in seconds.
    pub frame_ts: Option<f64>,
}

/// The ranking and eligibility fields a unit hit shows.
pub(super) struct UnitDisplay {
    pub title: String,
    pub page_type: Option<String>,
    pub updated: String,
    pub status: Option<String>,
}

pub(super) fn unit_display(ranking: &str, status: Option<String>) -> Result<UnitDisplay, Reason> {
    let Row {
        title,
        page_type,
        updated,
        ..
    } = serde_json::from_str(ranking).map_err(|_| Reason::PageUnported)?;
    Ok(UnitDisplay {
        title,
        page_type,
        updated,
        status: status.filter(|status| !status.is_empty()),
    })
}

/// A page's own bytes, read for a hit.
pub struct Stored {
    pub text: Text,
    pub revision: i64,
    /// The file's digest, when the store's own manifest does not name it.
    pub file: Option<String>,
    /// Whether the search reads less than the page's whole body.
    pub cut: bool,
    /// Whether the page can hold a comment that a reply leaves out.
    pub attributed: bool,
    /// The text that an extraction put on the page.
    pub extracted: Option<String>,
    /// The page below its front matter.
    pub body: String,
}

/// A page that the store does not own, as its file holds it: the manifest of a collection, and a further part of an
/// extraction.
struct Filed {
    text: String,
    /// The manifest's version. A part has none.
    version: i64,
    hash: String,
}

/// The store's assertions about a collection manifest, before its file is checked.
pub(super) type Manifest = (i64, String, Option<String>);

pub struct Pages<'a> {
    reader: &'a Reader<'a>,
    config: &'a Config,
    pub passages: &'a Passages,
    silence: OnceCell<Silence>,
    behind: OnceCell<Behind>,
    facts: RefCell<HashMap<String, Rc<Facts>>>,
    pages: RefCell<HashMap<String, Rc<Page>>>,
    recalled: RefCell<HashMap<String, bool>>,
    /// Every page that `recalled` takes for one of the vault, once a caller needed them all.
    scope: OnceCell<HashSet<String>>,
    filed: RefCell<HashMap<String, Rc<Filed>>>,
}

impl<'a> Pages<'a> {
    pub fn new(reader: &'a Reader<'a>, config: &'a Config, passages: &'a Passages) -> Pages<'a> {
        Pages {
            reader,
            config,
            passages,
            silence: OnceCell::new(),
            behind: OnceCell::new(),
            facts: RefCell::default(),
            pages: RefCell::default(),
            recalled: RefCell::default(),
            scope: OnceCell::new(),
            filed: RefCell::default(),
        }
    }

    /// The page's type, status and time (`lexstore` ranking facts). A page without a row refuses: the worker
    /// then reports the search as partial.
    pub fn facts(&self, path: &str) -> Result<Rc<Facts>, Reason> {
        if let Some(known) = self.facts.borrow().get(path) {
            return Ok(known.clone());
        }
        type Columns = (Option<String>, bool, Option<String>, Option<String>);
        // A status that is no text, such as an unquoted day, counts as none (`lifecycle_statuses.canonical_class`). The
        // view tells the two apart by the kind that it writes before the value.
        let (page_type, media, script, status): Columns = self
            .reader
            .conn
            .prepare_cached(
                "SELECT json_extract(ranking_json, '$.page_type'), \
                 json_extract(ranking_json, '$.media_type') IS NOT NULL, \
                 json_extract(ranking_json, '$.letter_script'), \
                 CASE WHEN json_extract(eligibility_view_json, '$.view.status[0]') = 'scalar' \
                 AND json_type(eligibility_view_json, '$.view.status[1]') = 'text' \
                 THEN json_extract(eligibility_view_json, '$.view.status[1]') END \
                 FROM pages WHERE path = ? AND ranking_json IS NOT NULL AND eligibility_view_json IS NOT NULL",
            )
            .and_then(|mut statement| {
                statement
                    .query_row([path], |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?)))
                    .optional()
            })
            .map_err(self.reader.fail(Reason::PageUnported))?
            .ok_or(Reason::PageUnported)?;
        let facts = Rc::new(Facts {
            page_type,
            media,
            status: status.filter(|status| !status.is_empty()),
            script,
        });
        self.facts.borrow_mut().insert(path.to_owned(), facts.clone());
        Ok(facts)
    }

    /// The page's time alone, from its own column: a question about time asks it of every page in the lanes.
    pub fn updated(&self, path: &str) -> Result<String, Reason> {
        self.reader
            .conn
            .prepare_cached(
                "SELECT updated FROM pages \
                 WHERE path = ? AND ranking_json IS NOT NULL AND eligibility_view_json IS NOT NULL",
            )
            .and_then(|mut statement| statement.query_row([path], |row| row.get(0)).optional())
            .map_err(self.reader.fail(Reason::PageUnported))?
            .ok_or(Reason::PageUnported)
    }

    /// The page's text and facts. A page whose rows are behind its bytes refuses, because Python shows the bytes. `facts`
    /// and `updated` do not: Python ranks by the rows too.
    pub fn page(&self, path: &str) -> Result<Rc<Page>, Reason> {
        if let Some(known) = self.pages.borrow().get(path) {
            return Ok(known.clone());
        }
        if self.behind()?.touches(path) {
            return Err(Reason::DerivationBehind);
        }
        let row: Option<String> = self
            .reader
            .conn
            .prepare_cached("SELECT ranking_json FROM pages WHERE path = ?")
            .and_then(|mut statement| statement.query_row([path], |row| row.get(0)).optional())
            .map_err(self.reader.fail(Reason::StoreError))?
            .flatten();
        let row: Row = serde_json::from_str(&row.ok_or(Reason::PageUnported)?).map_err(|_| Reason::PageUnported)?;
        let page = Rc::new(Page {
            title: row.title,
            page_type: row.page_type,
            updated: row.updated,
            stems: row.stem_set,
            title_norm: row.title_norm,
            body_norm: row.body_norm,
            media_type: row.media_type,
            media_file: row.media_file,
            part: row.part_of.is_some(),
            links: row.outbound_targets,
            superseded_by: row.superseded_by,
            frame_ts: row.frame_ts,
        });
        self.pages.borrow_mut().insert(path.to_owned(), page.clone());
        Ok(page)
    }

    /// Reads which pages of the catalogue are the vault's, for a caller that asks about every page. Both questions
    /// are answered from indexes, which is far cheaper than a look at each page's row.
    pub fn survey(&self) -> Result<(), Reason> {
        let read = |sql: &str| -> Result<HashSet<String>, Reason> {
            let mut statement = self.reader.conn.prepare_cached(sql).map_err(self.reader.fail(Reason::StoreError))?;
            let rows = statement.query_map([], |row| row.get(0)).and_then(|rows| rows.collect());
            rows.map_err(self.reader.fail(Reason::StoreError))
        };
        if self.scope.get().is_none() {
            let mut held = read("SELECT path FROM pages")?;
            for path in read("SELECT path FROM pages WHERE in_vault < 1 OR in_vault > 1")? {
                held.remove(&path);
            }
            let _ = self.scope.set(held);
        }
        Ok(())
    }

    /// Whether recall may return this page: it speaks, and it is a page of the vault. In every search the lane by
    /// meaning and the graph also reach the notes outside the managed folder; `Query::scope` bounds the other lanes.
    /// Of a collection's folder it returns the manifest alone (`recall_policy.is_recall_candidate`).
    pub fn recalled(&self, path: &str) -> Result<bool, Reason> {
        if let Some(known) = self.recalled.borrow().get(path) {
            return Ok(*known);
        }
        if let Some(scope) = self.scope.get() {
            return self.recalled_in(path, scope.contains(path));
        }
        let held = self
            .reader
            .conn
            .prepare_cached("SELECT EXISTS(SELECT 1 FROM pages WHERE path = ? AND in_vault = 1)")
            .and_then(|mut statement| statement.query_row([path], |row| row.get(0)))
            .map_err(self.reader.fail(Reason::StoreError))?;
        self.recalled_in(path, held)
    }

    /// The same for a page of which the caller knows whether it is one of the vault.
    pub fn recalled_in(&self, path: &str, held: bool) -> Result<bool, Reason> {
        self.recalled_with(path, held, || self.manifest(path))
    }

    /// Like `recalled_in`, with manifest rows supplied by the list's count.
    pub(super) fn recalled_for_list(
        &self,
        path: &str,
        held: bool,
        manifest: impl FnOnce() -> Result<Manifest, Reason>,
    ) -> Result<bool, Reason> {
        self.recalled_with(path, held, || self.manifest_file(path, manifest()?))
    }

    /// The count checks recall admission for every parent proposed by the page query.
    pub(super) fn recalled_by_count(&self, path: &str) -> Result<bool, Reason> {
        self.recalled
            .borrow()
            .get(path)
            .copied()
            .ok_or(Reason::RowsOutdated)
    }

    fn recalled_with(
        &self,
        path: &str,
        mut held: bool,
        manifest: impl FnOnce() -> Result<Filed, Reason>,
    ) -> Result<bool, Reason> {
        // `recall_policy._canonical_relative`: a backslash is no part of a name that Python follows.
        held &= !path.contains('\\') && !self.silence()?.covers(path);
        let layered = held && self.in_layer(path)?;
        held &= !layered || path.rsplit('/').next() == Some(self.config.manifest.as_str());
        if held && layered {
            let manifest = manifest()?;
            self.filed.borrow_mut().insert(path.to_owned(), Rc::new(manifest));
        }
        self.recalled.borrow_mut().insert(path.to_owned(), held);
        Ok(held)
    }

    /// The manifest at `path`, when the store itself wrote its file and it names a profile that recall admits.
    /// Python reads the file, and it parses any other to decide, which the port does not.
    fn manifest(&self, path: &str) -> Result<Filed, Reason> {
        if !self.reader.has_table("collection_manifests")? || !self.reader.has_table("projection_state")? {
            return Err(Reason::PageUnported);
        }
        let manifest = self
            .reader
            .conn
            .prepare_cached(
                "SELECT m.manifest_version, m.manifest_hash, \
                 (SELECT published_sha256 FROM projection_state WHERE path = c.manifest_path AND kind = 'manifest') \
                 FROM collections c JOIN collection_manifests m \
                 ON m.collection_id = c.collection_id AND m.manifest_version = c.manifest_version \
                 WHERE c.manifest_path = ?",
            )
            .and_then(|mut statement| {
                statement.query_row([path], |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?))).optional()
            })
            .map_err(self.reader.fail(Reason::PageUnported))?
            .ok_or(Reason::PageUnported)?;
        self.manifest_file(path, manifest)
    }

    fn manifest_file(
        &self,
        path: &str,
        (version, held, published): Manifest,
    ) -> Result<Filed, Reason> {
        // The view that the store published orders the front matter in its own way. Before that the file is the
        // text that the store took in.
        let manifest = self.file(path, version, |hash| hash == held || published.as_deref() == Some(hash))?;
        let (front, _) = read::split_frontmatter(&manifest.text).ok_or(Reason::PageUnported)?;
        let mut lines = yaml::lines(front).ok_or(Reason::PageUnported)?;
        let profile = lines.find_map(|line| line.strip_prefix("semantic_profile:")).unwrap_or_default();
        if !self.config.profiles.contains(profile.trim()) {
            return Err(Reason::PageUnported);
        }
        Ok(manifest)
    }

    /// The file at `path`, when its digest is one that `known` takes.
    fn file(&self, path: &str, version: i64, known: impl Fn(&str) -> bool) -> Result<Filed, Reason> {
        let file = Path::new(&self.reader.state.vault.root).join(path);
        let bytes = held::plain(&file).ok().flatten().ok_or(Reason::ProjectionBehind)?;
        let hash = sha256::hex_digest(&bytes);
        if !known(&hash) {
            return Err(Reason::ProjectionBehind);
        }
        Ok(Filed { text: String::from_utf8(bytes).map_err(|_| Reason::PageUnported)?, version, hash })
    }

    /// The id and the digest in the page's file, by which Python names a hit (`page_names.read_identity`). The file is
    /// another version than the stored page while a write waits for the projector or an owner's edit is held.
    pub fn file_version(&self, path: &str) -> Result<(Option<String>, String), Reason> {
        let Filed { text, hash, .. } = self.file(path, 0, |_| true)?;
        // The same newlines as `vault.markdown_lf`.
        let text = text.replace("\r\n", "\n").replace('\r', "\n");
        let Some((front, _)) = read::split_frontmatter(&text) else { return Ok((None, hash)) };
        let front = yaml::parse(front, Mode::Frontmatter).map_err(|_| Reason::PageUnported)?;
        Ok(match read::identity(&front, &self.reader.state.names.identity_keys)? {
            Identity::Valid(id) => (Some(id), hash),
            Identity::Missing => (None, hash),
        })
    }

    /// The page as its file holds it, or None when the store owns it. The store owns nothing in a folder whose name
    /// starts with a dot, where the further parts of an extraction are: the catalogue names the bytes that it read.
    fn filed(&self, path: &str) -> Result<Option<Rc<Filed>>, Reason> {
        if let Some(known) = self.filed.borrow().get(path) {
            return Ok(Some(Rc::clone(known)));
        }
        if !self.page(path)?.part || self.reader.stored(path)? {
            return Ok(None);
        }
        let read: String = self.column(path, "SELECT content_hash FROM pages WHERE path = ?")?;
        let filed = Rc::new(self.file(path, 0, |hash| hash == read)?);
        self.filed.borrow_mut().insert(path.to_owned(), Rc::clone(&filed));
        Ok(Some(filed))
    }

    /// The pages whose rows the store could not make.
    pub fn behind(&self) -> Result<&Behind, Reason> {
        if let Some(known) = self.behind.get() {
            return Ok(known);
        }
        let read = Behind::read(self.reader)?;
        Ok(self.behind.get_or_init(|| read))
    }

    /// The Sources that another page replaced.
    pub fn silence(&self) -> Result<&Silence, Reason> {
        if let Some(known) = self.silence.get() {
            return Ok(known);
        }
        let read = Silence::read(self.reader)?;
        Ok(self.silence.get_or_init(|| read))
    }

    /// Whether the page still speaks for itself: a recall names the replacement of a Source and never that Source.
    pub fn speaks(&self, path: &str) -> Result<bool, Reason> {
        Ok(!self.silence()?.covers(path))
    }

    /// Whether the page belongs to a collection.
    pub fn in_layer(&self, path: &str) -> Result<bool, Reason> {
        for layer in &self.reader.state.vault.layer_roots {
            if below(path, layer).ok_or(Reason::PageUnported)? {
                return Ok(true);
            }
        }
        Ok(false)
    }

    /// `admissible` (`find.py`), for a ranked page.
    pub fn admissible(&self, path: &str) -> Result<bool, Reason> {
        Ok(!self.navigation(path) && self.recalled(path)?)
    }

    pub(super) fn navigation(&self, path: &str) -> bool {
        let name = path.rsplit('/').next().unwrap_or(path).to_lowercase();
        self.config.navigation.contains(&name)
    }

    /// The first folder of a page below the managed root, folded (`vault.in_append_only_tree`). The areas that it is
    /// compared with are ASCII, so a folder that this build cannot fold is none of them.
    fn area(&self, path: &str) -> String {
        let prefix = self.reader.state.vault.managed_prefix.as_str();
        let folded = |folder: &str| fold::casefold(folder).unwrap_or_default();
        // `prefix` is one folder with its slash, or nothing.
        let alias = || path.split_once('/').filter(|(head, _)| folded(head) + "/" == folded(prefix));
        let below = path.strip_prefix(prefix).or_else(|| alias().map(|(_, below)| below)).unwrap_or(path);
        folded(below.split('/').next().unwrap_or(below))
    }

    /// `transcript_passages.is_source`: the page lies in the captured Sources.
    pub fn is_source(&self, path: &str) -> bool {
        self.area(path) == self.config.sources
    }

    /// The type that a hit shows (`ParsedPage.listed_type`). Ranking reads the written type alone.
    pub fn listed_type<'p>(&'p self, path: &str, page: &'p Page) -> Result<Option<&'p str>, Reason> {
        if page.page_type.is_some()
            || path.rsplit('/').next() != Some(self.config.skill_file.as_str())
            || self.config.append_only.contains(&self.area(path))
        {
            return Ok(page.page_type.as_deref());
        }
        let front = self.reader.stored_frontmatter(path)?.ok_or(Reason::PageUnported)?;
        for key in ["name", "description"] {
            match front.get(key) {
                // The store keeps an unquoted day as text, and Python reads it as no text at all.
                Some(Value::String(text)) if dated(text) => return Err(Reason::PageUnported),
                // `vault_skills.recognise` reads a name without its links.
                Some(Value::String(text)) if key == "name" && text.contains("[[") => return Err(Reason::PageUnported),
                Some(Value::String(text)) if !text.trim_matches(space).is_empty() => {}
                _ => return Ok(None),
            }
        }
        Ok(Some(&self.config.skill_type))
    }

    /// The stored bytes of a page that becomes a hit, when nothing in them adds a field or a passage that the
    /// port does not render.
    pub fn stored(&self, path: &str, page: &Page) -> Result<Stored, Reason> {
        // A part ranks for its Source. Where the graph brings one, it stands alone, which is not ported.
        if page.part { Err(Reason::PageUnported) } else { self.lending(path, page) }
    }

    /// The same, of a page that lends its text to the hit of its Source.
    pub fn lending(&self, path: &str, page: &Page) -> Result<Stored, Reason> {
        let (source, revision, file) = match self.filed(path)? {
            Some(filed) => (filed.text.clone(), filed.version, Some(filed.hash.clone())),
            None => {
                let (source, revision) = self.owned(path)?;
                (source, revision, None)
            }
        };
        if source.starts_with('\u{feff}') {
            return Err(Reason::PageUnported);
        }
        // `vault.markdown_lf`
        let source = if source.contains('\r') { source.replace("\r\n", "\n").replace('\r', "\n") } else { source };
        let (front, body) = read::split_frontmatter(&source).unwrap_or(("", source.as_str()));
        self.silence()?.admit(front, &self.reader.state.names.identity_keys)?;
        let lines = yaml::lines(front).ok_or(Reason::PageUnported)?;
        let names = |key: &str| {
            lines.clone().any(|line| line.strip_prefix(key).is_some_and(|rest| rest.starts_with(':')))
        };
        // Wherever the word stands: a quoted key, or one before a space, is a key too.
        let mut refused = self.config.refuse_keys.iter().chain([&self.config.stopped]);
        if file.is_some() && refused.any(|key| front.contains(key.as_str())) {
            return Err(Reason::PageUnported);
        }
        // Only a page of an extraction can hold words that the extraction withheld.
        let extraction = page.media_type.is_some() || names(&self.passages.confidence);
        let searched = if extraction { self.passages.searched(body)? } else { Cow::Borrowed(body) };
        let shown = searched.trim_matches(space);
        // The catalogue's text is the worker's own reading of this page: any difference is a page that the
        // worker reads in another way.
        if shown.to_lowercase() != page.body_norm {
            return Err(Reason::PageUnported);
        }
        let extracted = if page.part { self.passages.part(&source) } else { self.passages.extracted(body)? };
        Ok(Stored {
            text: Text {
                title_norm: page.title_norm.clone(),
                body_norm: page.body_norm.clone(),
                body: shown.chars().collect(),
            },
            revision,
            file,
            cut: searched != body,
            attributed: self.passages.attributed(body),
            extracted: extracted.map(str::to_owned),
            body: body.to_owned(),
        })
    }

    /// The text below a page's front matter, with one kind of line end, and the revision that wrote it. A page whose
    /// text a reader may see less of refuses.
    pub fn body(&self, path: &str) -> Result<(String, i64), Reason> {
        self.recalled(path)?;
        let (source, revision) = match self.filed(path)? {
            Some(filed) => (filed.text.clone(), filed.version),
            None => self.owned(path)?,
        };
        let source = if source.contains('\r') { source.replace("\r\n", "\n").replace('\r', "\n") } else { source };
        let body = match read::split_frontmatter(&source) {
            Some((_, body)) => body,
            None if source.starts_with("---") || source.starts_with('\u{feff}') => return Err(Reason::PageUnported),
            None => source.as_str(),
        };
        if self.passages.attributed(body) {
            return Err(Reason::PageUnported);
        }
        Ok((body.to_owned(), revision))
    }

    /// Refuses a page whose front matter holds a key that this port has no rule for, or says that the reading of its
    /// file was stopped.
    pub fn lacks_refused_keys(&self, path: &str) -> Result<(), Reason> {
        let lacks = self.reader.stored_frontmatter_lacks(path, &self.config.refuse_keys)?;
        let stopped = self
            .reader
            .conn
            .prepare_cached("SELECT instr(coalesce(frontmatter_json, ''), ?) > 0 FROM store_pages WHERE path = ?")
            .and_then(|mut statement| {
                statement.query_row([self.config.stopped.as_str(), path], |row| row.get(0)).optional()
            })
            .map_err(self.reader.fail(Reason::StoreError))?
            .unwrap_or(false);
        if lacks && !stopped { Ok(()) } else { Err(Reason::PageUnported) }
    }

    /// Applies the same front matter exclusions to the keys and text selected with a candidate.
    pub(super) fn list_frontmatter(
        &self,
        keys: &[String],
        frontmatter: &str,
    ) -> Result<(), Reason> {
        if keys.iter().any(|key| self.config.refuse_keys.contains(key))
            || frontmatter.contains(&self.config.stopped)
        {
            return Err(Reason::PageUnported);
        }
        Ok(())
    }

    /// The bytes and the revision of a page that the store owns.
    fn owned(&self, path: &str) -> Result<(String, i64), Reason> {
        self.lacks_refused_keys(path)?;
        if self.reader.superseded(path)? {
            return Err(Reason::PageUnported);
        }
        let (body, revision): (Vec<u8>, i64) = self
            .reader
            .conn
            .prepare_cached("SELECT body, revision FROM store_pages WHERE path = ?")
            .and_then(|mut statement| {
                statement.query_row([path], |row| Ok((row.get(0)?, row.get(1)?))).optional()
            })
            .map_err(self.reader.fail(Reason::StoreError))?
            .ok_or(Reason::PageUnported)?;
        Ok((String::from_utf8(body).map_err(|_| Reason::PageUnported)?, revision))
    }

    /// The page's `title` as its front matter writes it, which its chunks start with.
    pub fn written_title(&self, path: &str) -> Result<Option<String>, Reason> {
        let parsed = |text: &str| {
            let (front, _) = read::split_frontmatter(text).ok_or(Reason::PageUnported)?;
            let front = yaml::parse(front, Mode::Frontmatter).map_err(|_| Reason::PageUnported)?;
            Ok(match front.get("title") {
                Some(Y::Str(title)) => Some(title.clone()),
                _ => None,
            })
        };
        if let Some(filed) = self.filed(path)? {
            return parsed(&filed.text);
        }
        let title: Option<String> = self.column(
            path,
            "SELECT CASE json_type(frontmatter_json, '$.title') \
             WHEN 'text' THEN json_extract(frontmatter_json, '$.title') END FROM store_pages WHERE path = ?",
        )?;
        // The store keeps an unquoted day as text, and Python reads it as no title.
        if title.as_ref().is_some_and(|title| dated(title)) { parsed(&self.owned(path)?.0) } else { Ok(title) }
    }

    /// The other names in the page's front matter.
    pub fn aliases(&self, path: &str) -> Result<Vec<String>, Reason> {
        // The manifest of a collection has no row among the stored pages.
        if self.in_layer(path)? {
            let text = |name| if let Y::Str(name) = name { Ok(name) } else { Err(Reason::PageUnported) };
            let control = self.reader.control;
            let aliases = header_value(&self.manifest_text(path)?, "aliases", control);
            return match aliases.ok_or_else(|| control.refusal(Reason::PageUnported))? {
                None | Some(Y::Null) => Ok(Vec::new()),
                Some(Y::Seq(names)) => names.into_iter().map(text).collect(),
                Some(name) => Ok(vec![text(name)?]),
            };
        }
        let held: Option<String> = self.column(path, "SELECT frontmatter_json -> '$.aliases' FROM store_pages WHERE path = ?")?;
        let held = held.map_or(Ok(Value::Null), |held| serde_json::from_str(&held)).map_err(|_| Reason::PageUnported)?;
        // The store keeps an unquoted day as text, and Python cannot read it as a name.
        let one = |name: Value| match name {
            Value::String(name) if !dated(&name) => Ok(name),
            _ => Err(Reason::PageUnported),
        };
        match held {
            Value::Null => Ok(Vec::new()),
            Value::Array(names) => names.into_iter().map(one).collect(),
            name => Ok(vec![one(name)?]),
        }
    }

    /// Where the capture date of a file comes from.
    pub fn capture_date_source(&self, path: &str) -> Result<Option<String>, Reason> {
        self.column(path, "SELECT capture_date_source FROM pages WHERE path = ?")
    }

    /// The digest of what a page's file holds.
    pub fn version(&self, path: &str) -> Result<String, Reason> {
        self.recalled(path)?;
        match self.filed(path)? {
            Some(filed) => Ok(filed.hash.clone()),
            None => self.column(path, "SELECT sha256 FROM store_pages WHERE path = ?"),
        }
    }

    /// The revision of a page that the reply names.
    pub fn revision(&self, path: &str) -> Result<i64, Reason> {
        if self.behind()?.touches(path) {
            return Err(Reason::DerivationBehind);
        }
        self.column(path, "SELECT revision FROM store_pages WHERE path = ?")
    }

    /// The same for a page that the reply only counts, which can be the manifest of a collection.
    pub fn counted(&self, path: &str) -> Result<i64, Reason> {
        match self.filed(path)? {
            Some(filed) => Ok(filed.version),
            None => self.revision(path),
        }
    }

    fn column<T: rusqlite::types::FromSql>(&self, path: &str, sql: &str) -> Result<T, Reason> {
        self.reader
            .conn
            .prepare_cached(sql)
            .and_then(|mut statement| statement.query_row([path], |row| row.get(0)).optional())
            .map_err(self.reader.fail(Reason::PageUnported))?
            .ok_or(Reason::PageUnported)
    }

    /// What a collection's manifest says. Its file holds it, whether or not the catalogue has a row for the page yet.
    pub fn manifest_text(&self, path: &str) -> Result<String, Reason> {
        if let Some(known) = self.filed.borrow().get(path) {
            return Ok(known.text.clone());
        }
        let manifest = Rc::new(self.manifest(path)?);
        self.filed.borrow_mut().insert(path.to_owned(), manifest.clone());
        Ok(manifest.text.clone())
    }

    /// Whether a page stands for a data file, by its name.
    pub fn card(&self, path: &str) -> bool {
        let path = path.to_lowercase();
        self.config.card_suffixes.iter().any(|suffix| path.ends_with(suffix.as_str()))
    }
}

/// Whether text of the store may be an unquoted day of the front matter.
pub fn dated(text: &str) -> bool {
    text.get(..10).is_some_and(|day| rank::calendar_day(day).is_some())
}

/// Whether a path lies below the root of a collection layer, which is ASCII (`admit`). A reader folds the case of the
/// folders (`recall_policy._is_structured_alias`), and the store also their width (`ownership.relevant`). None where the
/// two differ, or where this build cannot fold the path: the page is then the store's for one part of Python alone.
fn below(path: &str, layer: &str) -> Option<bool> {
    let head = &path.as_bytes()[..path.len().min(layer.len() + 1)];
    if head.is_ascii() && !path.contains('\\') {
        return Some(head.strip_suffix(b"/").is_some_and(|folder| folder.eq_ignore_ascii_case(layer.as_bytes())));
    }
    let root = layer.to_ascii_lowercase() + "/";
    let owned = fold::label_key(&path.replace('\\', "/"))?.starts_with(&root);
    let read = fold::casefold(path)?.starts_with(&root);
    (owned == read).then_some(read)
}

#[cfg(test)]
mod tests {
    use super::below;

    /// A row of a collection would pass for a page of its own where its folder is written in another case, and a page
    /// for a row where only the store takes the folder for a collection's.
    #[test]
    fn a_collection_layer_is_known_in_every_spelling() {
        let layer = "Base/Records";
        for path in ["Base/Records/a.md", "base/RECORDS/a/b.md", "Ba\u{17f}e/Record\u{17f}/é.md"] {
            assert_eq!(below(path, layer), Some(true), "{path}");
        }
        for path in ["Base/Records", "Base/Records.md", "Base/Recorde\u{301}s/a.md", "Bäse/Records/a.md", "a.md", "Base/a\\b.md"] {
            assert_eq!(below(path, layer), Some(false), "{path}");
        }
        for path in ["Base/\u{ff32}ecords/a.md", "Base\u{ff0f}Records/a.md", "Base\\Records/a.md", "Base/\u{13a0}/a.md"] {
            assert_eq!(below(path, layer), None, "{path}");
        }
    }
}
