//! The links of a page's body as an agent reads them: `[[Title]]` in place of the stored target, where the title
//! written back names the same page (`vault.render_title_links`). A link resolves in the order of
//! `vault._normalize_wikilink`, over the pages of the snapshot and the loose files.
//!
//! Python borrows a resolver that a background pass builds, and shows the stored text while none is current. The
//! port reads the same rows by index, so it always has the answer of a current resolver.

use std::cell::{OnceCell, RefCell};
use std::collections::{BTreeSet, HashMap, HashSet};

use rusqlite::{Connection, OptionalExtension};
use serde::Deserialize;

use crate::fold;
use crate::loose::{self, key_of, stem_of, Files, Title};
use crate::protocol::{Reason, Record};
use crate::read::{steady_file, Reader};
use crate::sha256;
use crate::silence::Silence;
use crate::store::Control;

/// The `links` part of the frame's `state.read`.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// `vault._LINK_TITLE_REFUSED`: a title that holds one of these is no link text.
    title_refused: Vec<char>,
    /// `pages.file_type` of a picture. A read adds pointers to the pictures that its body links.
    picture: String,
    /// `picture_pointers.READ_BUDGET.links`, past which the read says that it left links unchecked.
    budget: usize,
}

/// A link in a body: the byte range of `[[target|alias]]`.
type Span = (usize, usize);

/// The body as shown, and the pages that decided it.
pub struct Shown {
    pub body: String,
    pub records: Vec<Record>,
}

/// What a link names.
#[derive(Clone, Debug, PartialEq, Eq)]
enum Found {
    None,
    One(String),
    Many(Vec<String>),
}

impl Found {
    fn of(paths: BTreeSet<String>) -> Found {
        let mut paths: Vec<String> = paths.into_iter().collect();
        match paths.len() {
            0 => Found::None,
            1 => Found::One(paths.remove(0)),
            _ => Found::Many(paths),
        }
    }

    fn paths(&self) -> &[String] {
        match self {
            Found::None => &[],
            Found::One(path) => std::slice::from_ref(path),
            Found::Many(paths) => paths,
        }
    }
}

/// A page whose derivation has not run: its rows are those of older bytes, or none.
struct Waiting {
    path: String,
    /// None for a page that was deleted, whose rows wait to go.
    body: Option<Vec<u8>>,
    title: OnceCell<Title>,
}

type LoosePage = (i64, Option<String>);

/// Paths by the name that a lookup asks for.
type Named<'a> = HashMap<&'a str, Vec<&'a str>>;

/// The lookups of one body's links inside the window.
pub struct Links<'a> {
    reader: &'a Reader<'a>,
    conn: &'a Connection,
    control: &'a Control,
    rules: &'a Rules,
    managed_prefix: &'a str,
    files: &'a Files,
    silence: &'a Silence,
    waiting: Vec<Waiting>,
    loose_paths: Named<'a>,
    loose_stems: Named<'a>,
    loose_titles: Named<'a>,
    loose_unread: Vec<(&'a str, Option<String>)>,
    /// A named file's release revision and its title from the same bytes.
    loose_pages: RefCell<HashMap<String, Option<LoosePage>>>,
    found: HashMap<String, Found>,
    /// Each file name's pages by `fold::name_key`, read when a link first gets as far as Obsidian's rule.
    names: Option<HashMap<String, Vec<String>>>,
}

impl<'a> Links<'a> {
    pub fn new(
        reader: &'a Reader<'a>,
        rules: &'a Rules,
        managed_prefix: &'a str,
        files: &'a Files,
        silence: &'a Silence,
    ) -> Result<Links<'a>, Reason> {
        let (conn, control) = (reader.conn, reader.control);
        let mut links = Links {
            reader,
            conn,
            control,
            rules,
            managed_prefix,
            files,
            silence,
            waiting: Vec::new(),
            loose_paths: by_name(files.paths().map(|path| (key_of(path), path))),
            loose_stems: by_name(files.paths().map(|path| (stem_of(path), path))),
            loose_titles: by_name(files.titles()),
            loose_unread: files.unread(&|| !control.late())?,
            loose_pages: RefCell::default(),
            found: HashMap::new(),
            names: None,
        };
        let whole: bool = conn
            .query_row("SELECT (SELECT count(*) FROM pages) = (SELECT count(*) FROM wikilink_keys)", [], |row| row.get(0))
            .map_err(links.fail(Reason::LinksBehind))?;
        if !whole {
            return Err(Reason::LinksBehind);
        }
        let waiting = {
            let mut rows = conn
                .prepare(
                    "SELECT q.path, s.body FROM store_derivation_queue q LEFT JOIN store_pages s ON s.path = q.path \
                     WHERE q.operation = 'derive'",
                )
                .map_err(links.fail(Reason::StoreError))?;
            let read = |row: &rusqlite::Row| {
                Ok(Waiting { path: row.get(0)?, body: row.get(1)?, title: OnceCell::new() })
            };
            let waiting = rows.query_map([], read).and_then(Iterator::collect);
            waiting.map_err(links.fail(Reason::StoreError))?
        };
        links.waiting = waiting;
        Ok(links)
    }

    fn fail(&self, fallback: Reason) -> impl Fn(rusqlite::Error) -> Reason + 'a {
        let control = self.control;
        move |_error| control.stop_reason().unwrap_or(fallback)
    }

    /// `commands._show_links_by_title`, when `titled`, and what `commands._with_picture_pointers` needs: that no
    /// link names a picture.
    pub fn show(&mut self, body: &str, titled: bool) -> Result<Shown, Reason> {
        let spans = links_of(body)?;
        let mut named = HashSet::new();
        let mut pictures = BTreeSet::new();
        let mut code = None;
        let mut pieces = String::new();
        let mut cursor = 0;
        let mut decided = BTreeSet::new();
        for (start, end) in spans {
            self.control.stop_reason().map_or(Ok(()), Err)?;
            let inner = &body[start + 2..end - 2];
            let literal = inner.split_once('|').map_or(inner, |(target, _)| target);
            let target = strip(literal);
            let (key, anchor) = page_key(target);
            let masked_page;
            let (page, picture_key) = if target.contains('`') {
                // A code span can hide a pipe or an anchor. Picture pointers read past the hidden mark,
                // while the title rewrite still sees it in the stored text.
                let masked = match &code {
                    Some(masked) => masked,
                    None if titled && origins(body).is_empty() => code.insert(without_code(body)),
                    None => return Err(Reason::PageUnported),
                };
                if masked[start + 2..start + 2 + literal.len()].contains(&b'`') {
                    return Err(Reason::PageUnported);
                }
                masked_page = target_in(body, masked, (start, end));
                (masked_page.as_str(), page_key(&masked_page).0)
            } else {
                (strip(target.split('#').next().unwrap_or_default()), key.clone())
            };
            if !page.is_empty() && named.insert(page.to_owned()) && named.len() > self.rules.budget {
                return Err(Reason::PageUnported);
            }
            for path in self.resolve(&picture_key)?.paths() {
                if pictures.insert(path.clone()) && self.picture(path)? {
                    return Err(Reason::PageUnported);
                }
                decided.insert(path.clone());
            }
            if !titled {
                continue;
            }
            let found = self.resolve(&key)?;
            decided.extend(found.paths().iter().cloned());
            let Found::One(path) = found else { continue };
            // The title of a replaced Source can hold what its successor leaves out.
            if self.silence.covers(&path) {
                continue;
            }
            let Some(title) = self.title(&path)? else { continue };
            // A title free of these characters is always one whole link between its brackets.
            if title.contains(|character| self.rules.title_refused.contains(&character)) {
                continue;
            }
            let back = self.resolve(&page_key(&title).0)?;
            decided.extend(back.paths().iter().cloned());
            if back != Found::One(path) {
                continue;
            }
            pieces.push_str(&body[cursor..start + 2]);
            pieces.push_str(&title);
            pieces.push_str(anchor);
            cursor = start + 2 + inner.find('|').unwrap_or(inner.len());
        }
        pieces.push_str(&body[cursor..]);
        let records = decided.into_iter().map(|path| self.record(path)).collect::<Result<_, _>>()?;
        Ok(Shown { body: pieces, records })
    }

    fn record(&self, path: String) -> Result<Record, Reason> {
        let revision = match self.loose_page(&path)? {
            Some((revision, _)) => revision,
            None => self
                .conn
                .query_row("SELECT revision FROM store_pages WHERE path = ?", [&path], |row| row.get(0))
                .map_err(self.fail(Reason::DerivationBehind))?,
        };
        Ok(Record { unit: path.clone(), path, revision, fragment: String::new(), whole: false })
    }

    fn picture(&self, path: &str) -> Result<bool, Reason> {
        let kind: Option<String> = self
            .conn
            .query_row("SELECT file_type FROM pages WHERE path = ?", [path], |row| row.get(0))
            .map_err(self.fail(Reason::DerivationBehind))?;
        Ok(kind.is_some_and(|kind| kind == self.rules.picture))
    }

    /// The page's title as the resolver holds it. The catalogue's title leaves out an origin comment and the
    /// resolver's does not, so a page with one is read from its bytes.
    fn title(&self, path: &str) -> Result<Option<String>, Reason> {
        if let Some((_, title)) = self.loose_page(path)? {
            return Ok(title.map(|title| strip(&title).to_owned()).filter(|title| !title.is_empty()));
        }
        let (title, body): (Option<String>, Option<Vec<u8>>) = self
            .conn
            .query_row(
                "SELECT p.title, CASE WHEN CAST(s.body AS TEXT) LIKE '%exomem-origin%' THEN s.body END \
                 FROM pages p JOIN store_pages s ON s.path = p.path WHERE p.path = ?",
                [path],
                |row| Ok((row.get(0)?, row.get(1)?)),
            )
            .map_err(self.fail(Reason::DerivationBehind))?;
        let title = title.map(|title| strip(&title).to_owned()).filter(|title| !title.is_empty());
        let live = || !self.control.late();
        match body {
            Some(body) if loose::display_of_bytes(path, &body, &live)?.as_deref().map(strip) != title.as_deref() => {
                Err(Reason::PageUnported)
            }
            _ => Ok(title),
        }
    }

    /// `vault._normalize_wikilink` of a page key, for a reader who sees every page.
    fn resolve(&mut self, key: &str) -> Result<Found, Reason> {
        if let Some(found) = self.found.get(key) {
            return Ok(found.clone());
        }
        let found = self.resolved(key)?;
        self.found.insert(key.to_owned(), found.clone());
        Ok(found)
    }

    fn resolved(&mut self, key: &str) -> Result<Found, Reason> {
        if key.is_empty() {
            return Ok(Found::None);
        }
        let managed = format!("{}{key}", self.managed_prefix);
        let places = [key, managed.as_str()];
        for place in places {
            let held = self.at(place)?;
            if held.is_empty() {
                continue;
            }
            // A page with an identity keeps its path. One without gives way to a page that left the path.
            let mut left = self.left(place)?;
            left.retain(|path| !held.contains(path));
            if !left.is_empty() && !self.identified(&held)? {
                return Ok(Found::of(left));
            }
            return Ok(Found::of(held));
        }
        let bare = !key.contains('/');
        if bare {
            let filed = self.filed(key)?;
            if !filed.is_empty() {
                return Ok(Found::of(filed));
            }
        } else {
            for place in places {
                let left = self.left(place)?;
                if !left.is_empty() {
                    return Ok(Found::of(left));
                }
            }
        }
        let titled = self.titled(key)?;
        if !titled.is_empty() {
            return Ok(Found::of(titled));
        }
        if bare {
            let left = self.claiming("prior_stem = ?1", key)?;
            if !left.is_empty() {
                return Ok(Found::of(left));
            }
        }
        // Obsidian's rule names one file or none.
        match Found::of(self.named(key)?) {
            Found::Many(_) => Ok(Found::None),
            found => Ok(found),
        }
    }

    /// The derived pages of the vault that a lookup finds.
    fn listed(&self, sql: &str, key: &str) -> Result<BTreeSet<String>, Reason> {
        let mut rows = self.conn.prepare(sql).map_err(self.fail(Reason::StoreError))?;
        let paths = rows.query_map([key], |row| row.get(0)).and_then(Iterator::collect);
        let mut paths: BTreeSet<String> = paths.map_err(self.fail(Reason::StoreError))?;
        paths.retain(|path| !self.waits(path));
        Ok(paths)
    }

    fn waits(&self, path: &str) -> bool {
        self.waiting.iter().any(|page| page.path == path)
    }

    /// No page that still waits answers a lookup: Python would count it, and its rows are not current.
    fn settled(&self, waiting: impl Fn(&Waiting) -> bool) -> Result<(), Reason> {
        match self.waiting.iter().any(|page| page.body.is_some() && waiting(page)) {
            true => Err(Reason::DerivationBehind),
            false => Ok(()),
        }
    }

    /// The record and title of a file that the resolver reads from disk.
    fn loose_page(&self, path: &str) -> Result<Option<LoosePage>, Reason> {
        if !self.loose_paths.get(key_of(path)).is_some_and(|paths| paths.contains(&path)) {
            return Ok(None);
        }
        if let Some(read) = self.loose_pages.borrow().get(path) {
            return Ok(read.clone());
        }
        let source = match self.reader.manifest_file(path)? {
            Some((bytes, _, generation)) => Some((bytes, generation)),
            None => self.catalogued_file(path)?,
        };
        let read = source
            .map(|(bytes, revision)| {
                let title = loose::display_of_bytes(path, &bytes, &|| !self.control.late())?;
                Ok((revision, title))
            })
            .transpose()?;
        self.loose_pages.borrow_mut().insert(path.to_owned(), read.clone());
        Ok(read)
    }

    /// The door checks a loose note outside the managed root at the commit that read it. Its catalogue row
    /// must describe these bytes too, because Python may use either the catalogue or a resident copy for pictures.
    fn catalogued_file(&self, path: &str) -> Result<Option<(Vec<u8>, i64)>, Reason> {
        if path.starts_with(self.managed_prefix) || self.waits(path) {
            return Ok(None);
        }
        let indexed: Option<(String, i64)> = self
            .conn
            .query_row(
                "SELECT p.content_hash, CAST(m.value AS INTEGER) FROM pages p JOIN store_meta m ON m.key = 'commit_seq' \
                 WHERE p.path = ? AND p.in_vault = 1 AND p.file_type IS NOT NULL \
                 AND NOT EXISTS (SELECT 1 FROM store_pages s WHERE s.path = p.path)",
                [path],
                |row| Ok((row.get(0)?, row.get(1)?)),
            )
            .optional()
            .map_err(self.fail(Reason::StoreError))?;
        let Some((hash, revision)) = indexed else { return Ok(None) };
        let root = self.reader.state.loose_rule().root;
        let file = steady_file(root, path).filter(|(bytes, _)| sha256::hex_digest(bytes) == hash);
        Ok(file.map(|(bytes, _)| (bytes, revision)))
    }

    /// The files outside the store that Python counts under a name beside the stored pages.
    fn beside(&self, files: &Named, name: &str) -> Result<BTreeSet<String>, Reason> {
        let mut found = BTreeSet::new();
        for path in files.get(name).into_iter().flatten() {
            self.loose_page(path)?.ok_or(Reason::PageUnported)?;
            found.insert((*path).to_owned());
        }
        Ok(found)
    }

    /// The pages at a path without its extension.
    fn at(&self, place: &str) -> Result<BTreeSet<String>, Reason> {
        self.settled(|page| key_of(&page.path) == place)?;
        let mut found = self.beside(&self.loose_paths, place)?;
        found.extend(self.listed(
            "SELECT k.path FROM wikilink_keys k JOIN pages p ON p.path = k.path WHERE k.path_key = ? AND p.in_vault = 1",
            place,
        )?);
        Ok(found)
    }

    fn filed(&self, stem: &str) -> Result<BTreeSet<String>, Reason> {
        self.settled(|page| stem_of(&page.path) == stem)?;
        let mut found = self.beside(&self.loose_stems, stem)?;
        found.extend(self.listed(
            "SELECT k.path FROM wikilink_keys k JOIN pages p ON p.path = k.path WHERE k.stem_key = ? AND p.in_vault = 1",
            stem,
        )?);
        Ok(found)
    }

    fn titled(&self, name: &str) -> Result<BTreeSet<String>, Reason> {
        let key = fold::title_key(name).ok_or(Reason::PageUnported)?;
        for page in self.waiting.iter().filter(|page| page.title.get().is_none()) {
            let Some(body) = &page.body else { continue };
            let title = loose::title_of_bytes(&page.path, body, &|| !self.control.late())?;
            page.title.get_or_init(|| title);
        }
        let may = |path: &str, text: Option<&str>| text.is_none_or(|text| loose::may_hold(&key, path, text));
        self.settled(|page| match page.title.get() {
            Some(Title::Key(held)) => *held == key,
            Some(Title::Unread) => may(&page.path, page.body.as_deref().map(String::from_utf8_lossy).as_deref()),
            Some(Title::None) | None => false,
        })?;
        if self.loose_unread.iter().any(|(path, text)| may(path, text.as_deref())) {
            return Err(Reason::PageUnported);
        }
        let mut found = self.beside(&self.loose_titles, &key)?;
        let mut rows = self.listed(
            "SELECT k.path FROM wikilink_keys k JOIN pages p ON p.path = k.path WHERE k.title_key = ? AND p.in_vault = 1",
            &key,
        )?;
        // The row of a file outside the store can hold an older title than the file, which the walk has read.
        rows.retain(|path| !self.loose_paths.contains_key(key_of(path)));
        found.extend(rows);
        Ok(found)
    }

    /// The live pages that left a path (`PriorClaims.claimants`, `vault._live_claimants`).
    fn left(&self, place: &str) -> Result<BTreeSet<String>, Reason> {
        // A key that still ends in `.md` had two, and only the last is an extension.
        let bare = if place.ends_with(".md") { "" } else { " OR prior_path = ?1" };
        self.claiming(&format!("prior_path = ?1 || '.md'{bare}"), place)
    }

    fn claiming(&self, rule: &str, key: &str) -> Result<BTreeSet<String>, Reason> {
        // A store that an older build set up has no such table yet, and Python then finds no claim.
        let missing = self
            .conn
            .query_row("SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'prior_paths'", [], |_| Ok(()))
            .optional()
            .map_err(self.fail(Reason::StoreError))?
            .is_none();
        if missing {
            return Ok(BTreeSet::new());
        }
        let claimed = format!("SELECT path FROM prior_paths WHERE {rule}");
        let mut rows = self.conn.prepare(&claimed).map_err(self.fail(Reason::StoreError))?;
        let paths = rows.query_map([key], |row| row.get::<_, String>(0)).and_then(Iterator::collect);
        let paths: BTreeSet<String> = paths.map_err(self.fail(Reason::StoreError))?;
        let mut live = BTreeSet::new();
        for path in paths {
            live.extend(self.at(key_of(&path))?.into_iter().filter(|held| *held == path));
        }
        Ok(live)
    }

    fn identified(&self, held: &BTreeSet<String>) -> Result<bool, Reason> {
        for path in held {
            let valid = self
                .conn
                .query_row("SELECT 1 FROM identities WHERE path = ? AND status = 'valid'", [path], |_| Ok(()))
                .optional()
                .map_err(self.fail(Reason::StoreError))?;
            if valid.is_some() {
                return Ok(true);
            }
        }
        Ok(false)
    }

    /// Obsidian's rule (`obsidian_links.IndexResolver.resolve`): the file at this path, else each file whose path ends
    /// with it, however their case is written.
    fn named(&mut self, key: &str) -> Result<BTreeSet<String>, Reason> {
        let wanted = fold::name_key(without_suffix(strip(key))).ok_or(Reason::PageUnported)?;
        if wanted.is_empty() {
            return Ok(BTreeSet::new());
        }
        let leaf = wanted.rsplit('/').next().unwrap_or_default().to_owned();
        if self.names.is_none() {
            self.names = Some(self.every_name()?);
        }
        let held = self.names.as_ref().and_then(|names| names.get(&leaf)).cloned().unwrap_or_default();
        let (mut exact, mut tails) = (BTreeSet::new(), BTreeSet::new());
        for path in held {
            let place = fold::name_key(without_suffix(&path)).ok_or(Reason::PageUnported)?;
            if place == wanted {
                exact.insert(path);
            } else if place.strip_suffix(wanted.as_str()).is_some_and(|rest| rest.ends_with('/')) {
                tails.insert(path);
            }
        }
        let found = if exact.is_empty() { tails } else { exact };
        for path in &found {
            // `at` refuses a page that waits and a file outside the store.
            if !self.at(key_of(path))?.contains(path) {
                return Err(Reason::PageUnported);
            }
        }
        Ok(found)
    }

    fn every_name(&self) -> Result<HashMap<String, Vec<String>>, Reason> {
        let mut rows = self
            .conn
            .prepare("SELECT k.path FROM wikilink_keys k JOIN pages p ON p.path = k.path WHERE p.in_vault = 1")
            .map_err(self.fail(Reason::StoreError))?;
        let stored = rows.query_map([], |row| row.get::<_, String>(0)).and_then(Iterator::collect::<Result<Vec<_>, _>>);
        let mut paths = stored.map_err(self.fail(Reason::StoreError))?;
        paths.retain(|path| !self.waits(path));
        paths.extend(self.waiting.iter().filter(|page| page.body.is_some()).map(|page| page.path.clone()));
        paths.extend(self.files.paths().map(str::to_owned));
        let mut names: HashMap<String, Vec<String>> = HashMap::new();
        for path in paths {
            if path.split('/').any(|part| part.starts_with('.')) {
                continue;
            }
            let leaf = without_suffix(&path).rsplit('/').next().unwrap_or_default();
            let key = fold::name_key(leaf).ok_or(Reason::PageUnported)?;
            names.entry(key).or_default().push(path);
        }
        Ok(names)
    }
}

fn by_name<'a>(pairs: impl Iterator<Item = (&'a str, &'a str)>) -> Named<'a> {
    let mut named = Named::new();
    for (name, path) in pairs {
        named.entry(name).or_default().push(path);
    }
    named
}

/// `str.strip()`.
fn strip(text: &str) -> &str {
    text.trim_matches(fold::is_space)
}

/// `obsidian_links.without_suffix`: one Markdown extension less, however it is written.
pub fn without_suffix(text: &str) -> &str {
    let end = text.len().saturating_sub(3);
    match text.get(end..) {
        Some(extension) if extension.eq_ignore_ascii_case(".md") => &text[..end],
        _ => text,
    }
}

/// A link target's page as resolution keys it, and its anchor (`vault.split_wikilink_target`, `wikilink_page_key`).
fn page_key(target: &str) -> (String, &str) {
    let mut target = strip(target);
    if let Some(inner) = target.strip_prefix("[[").and_then(|rest| rest.strip_suffix("]]")) {
        target = strip(inner);
    }
    let target = strip(target.split('|').next().unwrap_or_default());
    let (page, anchor) = target.split_at(target.find('#').unwrap_or(target.len()));
    let page = page.trim_end_matches(fold::is_space);
    (strip(key_of(page)).trim_matches('/').to_owned(), anchor)
}

/// The links that a writer may rewrite (`vault._rewritable_wikilinks`): none in code, and none in an origin comment.
/// A link that touches such a comment refuses, because code around the comment can end it early.
fn links_of(body: &str) -> Result<Vec<Span>, Reason> {
    if !body.contains("[[") {
        return Ok(Vec::new());
    }
    let links = links_outside_code(body);
    let origins = origins(body);
    let touched = |(start, end): &Span| origins.iter().any(|(from, to)| start < to && from < end);
    if links.iter().any(touched) {
        return Err(Reason::PageUnported);
    }
    if !origins.is_empty() {
        // The picture pointers read the body without its origin comments, where two halves could meet as one link.
        let mut rest = String::new();
        let mut cursor = 0;
        for (from, to) in &origins {
            rest.push_str(&body[cursor.min(*from)..*from]);
            cursor = *to;
        }
        rest.push_str(&body[cursor..]);
        let texts = |text: &str, spans: &[Span]| -> Vec<String> {
            spans.iter().map(|(start, end)| text[*start..*end].to_owned()).collect()
        };
        if texts(&rest, &links_outside_code(&rest)) != texts(body, &links) {
            return Err(Reason::PageUnported);
        }
    }
    Ok(links)
}

/// The page that each link of a body names, without its anchor and its label. Python reads it from the text in which each
/// character of code is a blank.
pub(crate) fn targets(body: &str) -> Result<Vec<String>, Reason> {
    let links = links_of(body)?;
    if links.is_empty() {
        return Ok(Vec::new());
    }
    let masked = without_code(body);
    Ok(links.into_iter().map(|span| target_in(body, &masked, span)).collect())
}

fn target_in(body: &str, masked: &[u8], (start, end): Span) -> String {
    let (from, inner) = (start + 2, &body[start + 2..end - 2]);
    let read = |(at, letter): (usize, char)| if masked[from + at] == b' ' { ' ' } else { letter };
    let target: String = inner.char_indices().map(read).take_while(|letter| !matches!(letter, '|' | '#')).collect();
    strip(&target).to_owned()
}

/// Each `<!-- exomem-origin` comment at its longest: to the first `-->`, else to the end (`provenance.reserved_spans`).
/// Python's `re.IGNORECASE` takes the two Turkish letters for an `i`.
pub(crate) fn origins(body: &str) -> Vec<Span> {
    const ORIGIN: &str = "exomem-origin";
    let mut spans: Vec<Span> = Vec::new();
    for (start, opener) in body.match_indices("<!--") {
        let after = start + opener.len();
        let plain = |letter: char| if matches!(letter, 'ı' | 'İ') { 'i' } else { letter.to_ascii_lowercase() };
        let word = body[after..].trim_start_matches(fold::is_space).chars().map(plain);
        if word.take(ORIGIN.len()).eq(ORIGIN.chars()) {
            let end = body[after..].find("-->").map_or(body.len(), |at| after + at + 3);
            match spans.last_mut() {
                Some(last) if start < last.1 => last.1 = last.1.max(end),
                _ => spans.push((start, end)),
            }
        }
    }
    spans
}

/// `vault.find_body_wikilinks`: each `[[target]]` or `[[target|alias]]` on one line, outside fenced and inline code.
pub fn links_outside_code(text: &str) -> Vec<Span> {
    if text.contains('`') || text.contains("~~~") {
        links_in(&without_code(text))
    } else {
        links_in(text.as_bytes())
    }
}

/// `vault.iter_wikilinks`: the same in a text that has no code, in linear time.
pub fn links_in(masked: &[u8]) -> Vec<Span> {
    let mut spans = Vec::new();
    // `stop` is where the links that open before it can only close.
    let (mut at, mut stop) = (0, 0);
    while let Some(start) = masked[at..].windows(2).position(|pair| pair == b"[[").map(|found| at + found) {
        let target = start + 2;
        if stop < target {
            let found = masked[target..].iter().position(|byte| matches!(byte, b']' | b'\n'));
            stop = found.map_or(masked.len(), |found| target + found);
        }
        at = if stop == target || !masked[stop..].starts_with(b"]]") {
            stop
        } else if masked[target] == b'|' {
            // An empty target leaves a later opener free to open one.
            target
        } else {
            spans.push((start, stop + 2));
            stop + 2
        };
    }
    spans
}

/// `vault._mask_code_spans`: the text's bytes with each byte of code blanked, line ends kept.
fn without_code(text: &str) -> Vec<u8> {
    let mut masked = text.as_bytes().to_vec();
    let blank = |masked: &mut [u8]| masked.iter_mut().filter(|byte| **byte != b'\n').for_each(|byte| *byte = b' ');
    // The open fence: its character and length.
    let mut open: Option<(u8, usize)> = None;
    let mut start = 0;
    for line in text.split_inclusive('\n') {
        let end = start + line.len();
        let line = line.strip_suffix('\n').unwrap_or(line);
        let fence = fence_of(line);
        match (open, fence) {
            (None, None) => {}
            (None, Some((character, length, _))) => {
                open = Some((character, length));
                blank(&mut masked[start..end]);
            }
            (Some((character, length)), fence) => {
                blank(&mut masked[start..end]);
                if fence.is_some_and(|(other, run, rest)| {
                    other == character && run >= length && rest.chars().all(fold::is_space)
                }) {
                    open = None;
                }
            }
        }
        start = end;
    }
    blank_inline_code(&mut masked);
    masked
}

/// Blanks each run of backticks, other text on the same line, and as many backticks again.
pub fn blank_inline_code(masked: &mut [u8]) {
    let mut at = 0;
    while let Some(open) = masked[at..].iter().position(|byte| *byte == b'`') {
        let open = at + open;
        let inside = open + masked[open..].iter().take_while(|byte| **byte == b'`').count();
        let Some(close) = masked[inside..].iter().position(|byte| matches!(byte, b'`' | b'\n')) else { break };
        let close = inside + close;
        if masked[close] == b'\n' {
            at = close + 1;
            continue;
        }
        let closing = masked[close..].iter().take_while(|byte| **byte == b'`').count();
        // If the opening run is too long, Python retries at its suffix. An unused
        // suffix of the closing run is still free to open the next span.
        let paired = (inside - open).min(closing);
        masked[inside - paired..close + paired].fill(b' ');
        at = close + paired;
    }
}

/// A code fence at the start of a line, after three spaces at most: its character, its length and the rest.
fn fence_of(line: &str) -> Option<(u8, usize, &str)> {
    let text = line.trim_start_matches(' ');
    let character = *text.as_bytes().first().filter(|byte| matches!(byte, b'`' | b'~'))?;
    let run = text.bytes().take_while(|byte| *byte == character).count();
    (line.len() - text.len() <= 3 && run >= 3).then(|| (character, run, &text[run..]))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn texts(body: &str) -> Vec<&str> {
        links_outside_code(body).into_iter().map(|(start, end)| &body[start..end]).collect()
    }

    /// Catches a link rewritten inside code, which Python keeps as stored, and a link missed after code that does
    /// not close where a simpler scan thinks it does.
    #[test]
    fn a_link_counts_only_outside_code() {
        for (body, links) in [
            ("[[a]] `[[b]]` [[c|d `e` f]]", vec!["[[a]]", "[[c|d `e` f]]"]),
            ("``[[a]]` [[b]]``", vec!["[[b]]"]),
            ("x ```[[a]]` [[b]]", vec!["[[b]]"]),
            ("```[[a]]` [[b]]\n[[c]]", vec![]),
            ("`[[a]]\n[[b]]`", vec!["[[a]]", "[[b]]"]),
            ("   ~~~ info\n[[a]]\n~~\n[[b]]\n~~~~  \n[[c]]", vec!["[[c]]"]),
            ("    ```\n[[a]]", vec!["[[a]]"]),
            ("```\n[[a]]\n~~~\n[[b]]\n", vec![]),
            ("[[]] [[a\n]] [[|b]] [[c|]] [[[d]]] [[é|ü]]", vec!["[[c|]]", "[[[d]]", "[[é|ü]]"]),
        ] {
            assert_eq!(texts(body), links, "{body:?}");
        }
    }

    /// Catches a page named by the code in a link, which Python reads as blanks, one for each character.
    #[test]
    fn a_link_names_a_page_without_the_code_in_it() {
        for (body, named) in [
            ("[[Tide `chart`]] [[Tide `ö` table#Low|x]] [[`a|b`c]]", vec!["Tide", "Tide     table", "c"]),
            ("[[`Tide`|a label]] [[#Low]]", vec!["", ""]),
            // What is left of the marks after one look would hide this link from a second one.
            ("``a` [[Tide]] x`", vec!["Tide"]),
        ] {
            assert_eq!(targets(body).unwrap(), named, "{body}");
        }
    }

    #[test]
    fn a_target_is_keyed_without_its_extension_its_slashes_and_its_anchor() {
        for (target, key, anchor) in [
            ("Notes/Tide table.md#Low water", "Notes/Tide table", "#Low water"),
            ("/Tide table/", "Tide table", ""),
            ("Tide.md.md", "Tide.md", ""),
            ("#Low water", "", "#Low water"),
            ("Tide #a#b", "Tide", "#a#b"),
        ] {
            assert_eq!(page_key(target), (key.to_owned(), anchor), "{target}");
        }
    }

    /// Catches a rewrite inside the comment that records where a text came from.
    #[test]
    fn a_link_that_touches_an_origin_comment_refuses_and_other_comments_do_not_count() {
        assert_eq!(links_of("<!-- [[a]] -->").map(|links| links.len()), Ok(1));
        assert_eq!(links_of("[[a]] <!-- Exomem-Origin:v1 x --> [[b]]").map(|links| links.len()), Ok(2));
        assert_eq!(links_of("<!--\nexomem-origin [[a]] -->"), Err(Reason::PageUnported));
        assert_eq!(links_of("<!-- exomem-origin\n[[a]]"), Err(Reason::PageUnported));
        for turkish in ['ı', 'İ'] {
            assert_eq!(links_of(&format!("<!-- exomem-or{turkish}gin [[a]] -->")), Err(Reason::PageUnported));
        }
        assert_eq!(links_of("[<!-- exomem-origin -->[a]] [[b]]"), Err(Reason::PageUnported));
    }
}
