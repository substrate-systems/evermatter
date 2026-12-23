//! What a search reads of the pages it ranks and shows: the facts and the text in the catalogue's ranking row,
//! and the stored bytes of a page that becomes a hit.
//!
//! Python ranks and shows pages, so these rows are keyed by path. One request reads each page at most once.

use std::borrow::Cow;
use std::cell::{OnceCell, RefCell};
use std::collections::{BTreeSet, HashMap, HashSet};
use std::path::Path;
use std::{fs, io};
use std::rc::Rc;

use rusqlite::OptionalExtension;
use serde::Deserialize;
use serde_json::Value;

use crate::protocol::Reason;
use crate::read::{self, Reader};
use crate::records::header_value;
use crate::sha256;
use crate::yaml::Y;

use super::excerpt::Text;
use super::passage::{timed_lines, Passages};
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
    /// `vault_skills`: the file name of a skill page, lower-case. Its type can come from the skill format.
    skill_file: String,
    /// `dataset_values._CARD_SUFFIXES`: pages that stand for a data file.
    card_suffixes: Vec<String>,
    /// The name of the file that describes a collection.
    manifest: String,
    /// `collection_profiles.PROFILES`: the profiles whose collections recall may return.
    profiles: HashSet<String>,
    /// Keys whose presence makes a hit read by a rule that this port does not have.
    pub refuse_keys: Vec<String>,
}

/// The part of `pages.ranking_json` that this port reads (`find_types.RankingPage`).
#[derive(Deserialize)]
struct Row {
    page_type: Option<String>,
    media_type: Option<String>,
    parent_media: Option<String>,
    media_file: Option<String>,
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
    /// The page names the page that replaces it.
    pub superseded: bool,
    plain: bool,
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
}

/// The manifest of a collection, which is a page too: what its file holds.
struct Manifest {
    text: String,
    version: i64,
    hash: String,
}

pub struct Pages<'a> {
    reader: &'a Reader<'a>,
    config: &'a Config,
    passages: &'a Passages,
    /// The folder of the receipts of replaced Sources (`source_corrections.receipt_root`).
    receipts: &'a Path,
    replaced: OnceCell<Rc<BTreeSet<String>>>,
    facts: RefCell<HashMap<String, Rc<Facts>>>,
    pages: RefCell<HashMap<String, Rc<Page>>>,
    recalled: RefCell<HashMap<String, bool>>,
    manifests: RefCell<HashMap<String, Rc<Manifest>>>,
}

impl<'a> Pages<'a> {
    pub fn new(
        reader: &'a Reader<'a>,
        config: &'a Config,
        passages: &'a Passages,
        receipts: &'a Path,
    ) -> Pages<'a> {
        Pages {
            reader,
            config,
            passages,
            receipts,
            replaced: OnceCell::new(),
            facts: RefCell::default(),
            pages: RefCell::default(),
            recalled: RefCell::default(),
            manifests: RefCell::default(),
        }
    }

    /// The page's type, status and time (`lexstore` ranking facts). A page without a row refuses: the worker
    /// then reports the search as partial.
    pub fn facts(&self, path: &str) -> Result<Rc<Facts>, Reason> {
        if let Some(known) = self.facts.borrow().get(path) {
            return Ok(known.clone());
        }
        type Columns = (Option<String>, bool, Option<String>, Option<String>, Option<String>, Option<String>);
        let (page_type, media, updated, script, status_kind, status): Columns = self
            .reader
            .conn
            .prepare_cached(
                "SELECT json_extract(ranking_json, '$.page_type'), \
                 json_extract(ranking_json, '$.media_type') IS NOT NULL, \
                 json_extract(ranking_json, '$.updated'), \
                 json_extract(ranking_json, '$.letter_script'), \
                 json_type(eligibility_view_json, '$.view.status[1]'), \
                 CASE json_type(eligibility_view_json, '$.view.status[1]') \
                 WHEN 'text' THEN json_extract(eligibility_view_json, '$.view.status[1]') END \
                 FROM pages WHERE path = ? AND ranking_json IS NOT NULL AND eligibility_view_json IS NOT NULL",
            )
            .and_then(|mut statement| {
                statement
                    .query_row([path], |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?, row.get(4)?, row.get(5)?)))
                    .optional()
            })
            .map_err(self.reader.fail(Reason::PageUnported))?
            .ok_or(Reason::PageUnported)?;
        // A status that is no plain text is read by its YAML type, which the port does not carry.
        if !matches!(status_kind.as_deref(), None | Some("null" | "text")) {
            return Err(Reason::PageUnported);
        }
        let facts = Rc::new(Facts {
            page_type,
            media,
            status: status.filter(|status| !status.is_empty()),
            updated: updated.unwrap_or_default(),
            script,
        });
        self.facts.borrow_mut().insert(path.to_owned(), facts.clone());
        Ok(facts)
    }

    pub fn page(&self, path: &str) -> Result<Rc<Page>, Reason> {
        if let Some(known) = self.pages.borrow().get(path) {
            return Ok(known.clone());
        }
        let row: Option<String> = self
            .reader
            .conn
            .prepare_cached("SELECT ranking_json FROM pages WHERE path = ?")
            .and_then(|mut statement| statement.query_row([path], |row| row.get(0)).optional())
            .map_err(self.reader.fail(Reason::StoreError))?
            .flatten();
        let row: Row = serde_json::from_str(&row.ok_or(Reason::PageUnported)?).map_err(|_| Reason::PageUnported)?;
        let plain = row.parent_media.is_none() && row.part_of.is_none() && row.superseded_by.is_empty();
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
            superseded: !row.superseded_by.is_empty(),
            plain,
        });
        self.pages.borrow_mut().insert(path.to_owned(), page.clone());
        Ok(page)
    }

    /// Whether recall may return this page: it is in the catalogue's knowledge scope. Of a collection's folder it
    /// returns the manifest alone (`recall_policy.is_recall_candidate`).
    pub fn recalled(&self, path: &str) -> Result<bool, Reason> {
        if let Some(known) = self.recalled.borrow().get(path) {
            return Ok(*known);
        }
        let mut held: bool = self
            .reader
            .conn
            .prepare_cached("SELECT EXISTS(SELECT 1 FROM pages WHERE path = ? AND in_kb = 1)")
            .and_then(|mut statement| statement.query_row([path], |row| row.get(0)))
            .map_err(self.reader.fail(Reason::StoreError))?;
        let layered = held && self.in_layer(path);
        held &= !layered || path.rsplit('/').next() == Some(self.config.manifest.as_str());
        if held && layered {
            let manifest = self.manifest(path)?;
            self.manifests.borrow_mut().insert(path.to_owned(), Rc::new(manifest));
        }
        self.recalled.borrow_mut().insert(path.to_owned(), held);
        Ok(held)
    }

    /// The manifest at `path`, when the store itself wrote its file and it names a profile that recall admits.
    /// Python reads the file, and it parses any other to decide, which the port does not.
    fn manifest(&self, path: &str) -> Result<Manifest, Reason> {
        if !self.reader.has_table("collection_manifests")? || !self.reader.has_table("projection_state")? {
            return Err(Reason::PageUnported);
        }
        let (version, held, published): (i64, String, Option<String>) = self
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
        let file = Path::new(&self.reader.state.vault.root).join(path);
        let whole = std::fs::symlink_metadata(&file).is_ok_and(|held| held.is_file());
        let bytes = std::fs::read(&file).map_err(|_| Reason::ProjectionBehind)?;
        let hash = sha256::hex_digest(&bytes);
        // The view that the store published orders the front matter in its own way. Before that the file is the
        // text that the store took in.
        if !whole || (hash != held && published.as_ref() != Some(&hash)) {
            return Err(Reason::ProjectionBehind);
        }
        let text = String::from_utf8(bytes).map_err(|_| Reason::PageUnported)?;
        let manifest = Manifest { text, version, hash };
        let (front, _) = read::split_frontmatter(&manifest.text).ok_or(Reason::PageUnported)?;
        let profile = front.lines().find_map(|line| line.strip_prefix("semantic_profile:")).unwrap_or_default();
        if !self.config.profiles.contains(profile.trim()) {
            return Err(Reason::PageUnported);
        }
        Ok(manifest)
    }

    /// Whether the page still speaks for itself: a recall names the replacement of a Source and never the Source that it
    /// replaced (`source_corrections.unreplaced`).
    pub fn speaks(&self, path: &str) -> Result<bool, Reason> {
        Ok(!self.replaced()?.contains(path))
    }

    /// The pages that a receipt replaces. A receipt is named after the identity of the replaced page.
    pub fn replaced(&self) -> Result<Rc<BTreeSet<String>>, Reason> {
        if let Some(known) = self.replaced.get() {
            return Ok(known.clone());
        }
        let mut replaced = BTreeSet::new();
        let receipts = match fs::read_dir(self.receipts) {
            Ok(receipts) => Some(receipts),
            Err(error) if error.kind() == io::ErrorKind::NotFound => None,
            Err(_) => return Err(Reason::VaultLayout),
        };
        for receipt in receipts.into_iter().flatten() {
            let name = receipt.map_err(|_| Reason::VaultLayout)?.file_name();
            let Some(id) = name.to_str().and_then(|name| name.strip_suffix(".json")) else { continue };
            let lost = self.reader.fail(Reason::StoreError);
            let mut statement = self
                .reader
                .conn
                .prepare_cached("SELECT path FROM identities WHERE status = 'valid' AND exomem_id = ?")
                .map_err(&lost)?;
            let paths = statement.query_map([id], |row| row.get::<_, String>(0)).map_err(&lost)?;
            for path in paths {
                replaced.insert(path.map_err(&lost)?);
            }
        }
        Ok(self.replaced.get_or_init(|| Rc::new(replaced)).clone())
    }

    pub fn in_layer(&self, path: &str) -> bool {
        // The layer's roots are ASCII (`admit`), so an alias in another case or script cannot equal one but by
        // compatibility folding, which only a path that is not ASCII can need.
        let folded = path.to_lowercase();
        self.reader.state.vault.layer_roots.iter().any(|layer| {
            let layer = layer.to_lowercase();
            folded.strip_prefix(&layer).is_some_and(|rest| rest.starts_with('/'))
        })
    }

    /// `admissible` (`find.py`), for a ranked page.
    pub fn admissible(&self, path: &str) -> Result<bool, Reason> {
        let name = path.rsplit('/').next().unwrap_or(path).to_lowercase();
        Ok(!self.config.navigation.contains(&name) && self.recalled(path)?)
    }

    /// `transcript_passages.is_source`: the page lies in the captured Sources.
    pub fn is_source(&self, path: &str) -> bool {
        let prefix = &self.reader.state.vault.managed_prefix;
        let below = path
            .get(..prefix.len())
            .filter(|head| head.eq_ignore_ascii_case(prefix))
            .map_or(path, |_| &path[prefix.len()..]);
        below.split('/').next().unwrap_or(below).to_lowercase() == self.config.sources
    }

    /// The stored bytes of a page that becomes a hit, when nothing in them adds a field or a passage that the
    /// port does not render.
    pub fn stored(&self, path: &str, page: &Page) -> Result<Stored, Reason> {
        let name = path.rsplit('/').next().unwrap_or(path).to_lowercase();
        if !page.plain || (page.page_type.is_none() && name == self.config.skill_file) || self.card(path) {
            return Err(Reason::PageUnported);
        }
        let manifest = self.manifests.borrow().get(path).cloned();
        let (source, revision, file) = match manifest {
            Some(manifest) => (manifest.text.clone(), manifest.version, Some(manifest.hash.clone())),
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
        let names = |key: &str| {
            front.lines().any(|line| line.strip_prefix(key).is_some_and(|rest| rest.starts_with(':')))
        };
        if file.is_some() && self.config.refuse_keys.iter().any(|key| names(key)) {
            return Err(Reason::PageUnported);
        }
        // Only a page of an extraction can hold words that the extraction withheld.
        let extraction = page.media_type.is_some() || names(&self.passages.confidence);
        let searched = if extraction { self.passages.searched(body)? } else { Cow::Borrowed(body) };
        let shown = searched.trim_matches(space);
        // The catalogue's text is the worker's own reading of this page: any difference is a page that the
        // worker reads in another way.
        if shown.to_lowercase() != page.body_norm || (self.is_source(path) && timed_lines(body) > 1) {
            return Err(Reason::PageUnported);
        }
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
            extracted: self.passages.extracted(body)?.map(str::to_owned),
        })
    }

    /// The text below a page's front matter, with one kind of line end, and the revision that wrote it. A page whose
    /// text a reader may see less of refuses.
    pub fn body(&self, path: &str) -> Result<(String, i64), Reason> {
        self.recalled(path)?;
        let manifest = self.manifests.borrow().get(path).cloned();
        let (source, revision) = match manifest {
            Some(manifest) => (manifest.text.clone(), manifest.version),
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

    /// Refuses a page whose front matter holds a key that this port has no rule for.
    pub fn lacks_refused_keys(&self, path: &str) -> Result<(), Reason> {
        let lacks = self.reader.stored_frontmatter_lacks(path, &self.config.refuse_keys)?;
        if lacks { Ok(()) } else { Err(Reason::PageUnported) }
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
        let title: Option<String> = self.column(
            path,
            "SELECT CASE json_type(frontmatter_json, '$.title') \
             WHEN 'text' THEN json_extract(frontmatter_json, '$.title') END FROM store_pages WHERE path = ?",
        )?;
        // The store keeps an unquoted day or instant as text, and Python reads it as no title. Other words behind the day
        // make it a text for both.
        let instant = |title: &str| {
            let Some((day, rest)) = title.split_at_checked(10) else { return false };
            let rest = rest.strip_prefix(['T', 't']).unwrap_or(rest.trim_start_matches([' ', '\t']));
            rank::calendar_day(day).is_some() && (rest.is_empty() || rest.starts_with(|first: char| first.is_ascii_digit()))
        };
        match title {
            Some(title) if instant(&title) => Err(Reason::PageUnported),
            title => Ok(title),
        }
    }

    /// The other names in the page's front matter.
    pub fn aliases(&self, path: &str) -> Result<Vec<String>, Reason> {
        // The manifest of a collection has no row among the stored pages.
        if self.in_layer(path) {
            let text = |name| if let Y::Str(name) = name { Ok(name) } else { Err(Reason::PageUnported) };
            return match header_value(&self.manifest_text(path)?, "aliases").ok_or(Reason::PageUnported)? {
                None | Some(Y::Null) => Ok(Vec::new()),
                Some(Y::Seq(names)) => names.into_iter().map(text).collect(),
                Some(name) => Ok(vec![text(name)?]),
            };
        }
        let held: Option<String> = self.column(path, "SELECT frontmatter_json -> '$.aliases' FROM store_pages WHERE path = ?")?;
        let held = held.map_or(Ok(Value::Null), |held| serde_json::from_str(&held)).map_err(|_| Reason::PageUnported)?;
        let one = |name: Value| if let Value::String(name) = name { Ok(name) } else { Err(Reason::PageUnported) };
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
        match self.manifests.borrow().get(path) {
            Some(manifest) => Ok(manifest.hash.clone()),
            None => self.column(path, "SELECT sha256 FROM store_pages WHERE path = ?"),
        }
    }

    pub fn revision(&self, path: &str) -> Result<i64, Reason> {
        self.column(path, "SELECT revision FROM store_pages WHERE path = ?")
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
        if let Some(known) = self.manifests.borrow().get(path) {
            return Ok(known.text.clone());
        }
        let manifest = Rc::new(self.manifest(path)?);
        self.manifests.borrow_mut().insert(path.to_owned(), manifest.clone());
        Ok(manifest.text.clone())
    }

    /// Whether a page stands for a data file, by its name.
    pub fn card(&self, path: &str) -> bool {
        let path = path.to_lowercase();
        self.config.card_suffixes.iter().any(|suffix| path.ends_with(suffix.as_str()))
    }
}
