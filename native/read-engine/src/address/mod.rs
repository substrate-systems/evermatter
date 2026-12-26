//! `inspect_source_url`: which Sources hold one web address, and which one keeps a given file (`sources_by_url.lookup`),
//! for the vault's owner.
//!
//! The derived rows only propose pages. Each of them is read again from the store and its address is taken from its own
//! header, as Python does. A page that this port cannot read as Python does refuses the whole call, because a count
//! without it would be wrong.

mod bytes;
mod url;

use std::path::Path;

use rusqlite::OptionalExtension;
use serde::Deserialize;
use serde_json::Value;

use crate::fold;
use crate::json::J;
use crate::protocol::{Reason, Record, Reply, Request, Status, Timings};
use crate::read::{self, Identity, Reader};
use crate::sha256;
use crate::silence::Silence;
use crate::store::{Window, STORE_FILE};
use crate::yaml::{self, Y};

/// The most characters of an address that the operation takes (`commands.op_inspect_source_url`).
const MAX_URL_CHARS: usize = 2048;

/// `state.address` of the frame (`read_engine_address_state.address_frame_state`): what the reply depends on beside the
/// store, each value from the function or the constant that Python's own lookup reads.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct State {
    /// `lexstore._duplicate_index_store` answers for this vault. Without it Python says that it does not know.
    indexed: bool,
    /// `lexstore.SCHEMA_VERSION`.
    catalogue_schema: String,
    /// `duplicates.SOURCES`: the folder of the captured Sources.
    sources: String,
    /// `raw_protection.PREFIX`: the start of the name of a file or a folder that raw protection marks.
    protected_prefix: String,
    /// `reserved_paths.RELATIONS_FILE_SUFFIX`: the end of the only reserved file name that has no dot in front.
    relations_suffix: String,
    /// `source_coverage.CAPTURE_HEADING`.
    capture_heading: String,
    /// The statuses of a page that is a retired copy, so it holds nothing.
    retired: Vec<String>,
    /// The document forms that hold a work's text (`document_forms.holds_work_text`), in each spelling.
    full_texts: Vec<String>,
    /// `originals.binding_for` can say which media store the vault has. While it fails, Python counts no original.
    store_binding: bool,
    /// `sources_by_url.LIMIT`: the most Sources that one reply lists.
    limit: usize,
    /// The hosts of the services whose links have a row of their own (`link_providers`). Python maps such a link to the
    /// address of its item, looks under both addresses, and adds the parts of a video.
    item_hosts: Vec<String>,
    /// `upload_sessions.max_bytes_from_env`.
    max_upload_bytes: i64,
    /// `sources_by_url.discussion_settings` as compact JSON text, which keeps the order of its keys.
    discussion: String,
}

/// A lookup the engine may serve once its window opens.
pub struct Admitted {
    read: read::State,
    address: State,
    discussion: J,
    /// The canonical form of the address that the caller asks for.
    url: String,
    /// The hash of the file that the caller holds.
    sha256: Option<String>,
}

/// The decisions that read no store: who asks, what it asks, and the vault's configuration.
pub fn admit(request: &Request) -> Result<Admitted, Reason> {
    let read = read::admit_owner(request, &["mcp", "rest"])?;
    let sent = request.state.get("address").ok_or(Reason::BadFrame)?;
    let address = State::deserialize(sent).map_err(|_| Reason::BadFrame)?;
    let discussion = J::from_compact(&address.discussion).ok_or(Reason::BadFrame)?;
    let (url, sha256) = arguments(&request.args)?;
    if url::is_under(&url, &address.item_hosts) {
        return Err(Reason::ArgsUnported);
    }
    admit_vault(&read)?;
    read::governance_inert(&read.vault)?;
    if !address.indexed {
        return Err(Reason::RowsOutdated);
    }
    Ok(Admitted { read, address, discussion, url, sha256 })
}

/// The address in its canonical form, and the hash. A value that Python answers with an error is Python's to answer.
fn arguments(args: &Value) -> Result<(String, Option<String>), Reason> {
    let (mut asked, mut sha256) = (None, None);
    for (key, value) in args.as_object().ok_or(Reason::ArgsUnported)? {
        match key.as_str() {
            "url" => asked = value.as_str(),
            "sha256" if value.is_null() => {}
            "sha256" => sha256 = Some(value.as_str().filter(|hash| is_sha256(hash)).ok_or(Reason::ArgsUnported)?.to_owned()),
            _ => return Err(Reason::ArgsUnported),
        }
    }
    let asked = asked.filter(|asked| asked.chars().count() <= MAX_URL_CHARS).ok_or(Reason::ArgsUnported)?;
    let canonical = |url: &str| url::canonical_url(url).ok().flatten().ok_or(Reason::ArgsUnported);
    let url = canonical(asked)?;
    // Python takes the form twice. A space that stood before a fragment goes only the second time.
    if canonical(&url)? != url {
        return Err(Reason::ArgsUnported);
    }
    Ok((url, sha256))
}

/// The vault answers from its store, in one of the two layouts, and the worker can hold its files.
pub(crate) fn admit_vault(state: &read::State) -> Result<(), Reason> {
    let vault = &state.vault;
    let root = Path::new(&vault.root);
    let prefix = vault.managed_prefix.strip_suffix('/').unwrap_or(&vault.managed_prefix);
    let placed = match vault.layout.as_str() {
        "nested" => read::plain_segment(prefix),
        "root" => prefix.is_empty(),
        _ => false,
    };
    if !vault.store_mode {
        return Err(Reason::FileMode);
    }
    if !vault.held_fs {
        return Err(Reason::HeldFs);
    }
    if vault.custody || !root.is_absolute() || !placed || Path::new(&vault.managed) != root.join(prefix) {
        return Err(Reason::VaultLayout);
    }
    Ok(())
}

pub fn serve(request: &Request, admitted: &Admitted, window: &mut Window) -> Result<Reply, Reason> {
    let control = window.control();
    let revision = window.commit_seq;
    let conn = window.read(Path::new(STORE_FILE))?;
    let reader = Reader { conn, control: &control, state: &admitted.read };
    let look = Lookup { silence: Silence::read(&reader)?, reader, state: &admitted.address };
    look.current()?;
    let mut held = look.holders(&admitted.url)?;
    let count = held.len();
    held.reverse(); // the newest capture reads first
    let mut records: Vec<Record> = held.iter().map(Source::record).collect();
    let sources = held.iter().take(admitted.address.limit).map(|source| look.shown(source)).collect::<Result<_, _>>()?;
    let (state, summary) = match count {
        0 => ("none", format!("Not saved: no Source you can read holds {}.", admitted.url)),
        _ => ("found", format!("Already saved: {count} Source(s) hold {}.", admitted.url)),
    };
    let mut reply = vec![
        ("user_summary", J::Str(summary)),
        ("state", J::str(state)),
        ("url", J::str(&admitted.url)),
        ("count", J::Int(count as i64)),
        ("sources", J::Arr(sources)),
        ("max_upload_bytes", J::Int(admitted.address.max_upload_bytes)),
        ("discussion", admitted.discussion.clone()),
    ];
    if let Some(sha256) = &admitted.sha256 {
        let same = match look.keeper(sha256)? {
            None => J::obj([("state", J::str("none"))]),
            Some(source) => {
                if !held.iter().any(|other| other.path == source.path) {
                    records.push(source.record());
                }
                J::obj([("state", J::str("found")), ("ref", J::Str(source.reference)), ("path", J::Str(source.path))])
            }
        };
        reply.push(("same_bytes", same));
    }
    // A policy or a tombstone that landed while the pages were read would decide them anew.
    read::governance_inert(&admitted.read.vault)?;
    control.stop_reason().map_or(Ok(()), Err)?;
    Ok(Reply {
        id: Some(request.id.clone()),
        status: Status::Served,
        reason: None,
        reply: J::obj(reply),
        records,
        // The lookup writes no log.
        intents: Vec::new(),
        revision,
        timings: Timings::default(),
    })
}

/// One stored page with what its bytes say that it holds (`duplicates.PagePayload`).
struct Source {
    path: String,
    /// The canonical memory ref of the page.
    reference: String,
    revision: i64,
    front: Y,
    protected: bool,
    /// None for a page whose own text is what it holds.
    original: Option<Original>,
}

/// The file that a page keeps, as the page states it.
struct Original {
    /// Its path in the vault.
    path: String,
    sha256: String,
}

impl Source {
    fn record(&self) -> Record {
        Record {
            path: self.path.clone(),
            unit: self.reference.clone(),
            revision: self.revision,
            fragment: String::new(),
            whole: false,
        }
    }
}

struct Lookup<'a> {
    reader: Reader<'a>,
    state: &'a State,
    silence: Silence,
}

impl Lookup<'_> {
    /// The derived rows are whole and of the worker's own parser and schema, so a page that no row names holds nothing.
    /// A page whose derivation failed holds nobody back, as in Python (`derivation.holds_back`): it stays in the queue
    /// until a later try succeeds.
    fn current(&self) -> Result<(), Reason> {
        self.reader.parser_current()?;
        let (waiting, schema): (bool, Option<String>) = self
            .reader
            .conn
            .query_row(
                "SELECT EXISTS(SELECT 1 FROM store_derivation_queue WHERE failed_code IS NULL), \
                 (SELECT value FROM meta WHERE key = 'schema_version')",
                [],
                |row| Ok((row.get(0)?, row.get(1)?)),
            )
            .map_err(self.reader.fail(Reason::DerivationBehind))?;
        if schema.as_deref() != Some(&self.state.catalogue_schema) {
            return Err(Reason::RowsOutdated);
        }
        if waiting {
            return Err(Reason::DerivationBehind);
        }
        Ok(())
    }

    /// `duplicates.sources_by_url` for the owner, oldest first.
    fn holders(&self, url: &str) -> Result<Vec<Source>, Reason> {
        // `lexstore._SOURCE_URL_PATHS_SQL`.
        let mut held = Vec::new();
        for path in self.candidates("SELECT path FROM pages WHERE source_url = ? ORDER BY mtime_ns, path", url)? {
            if self.silence.covers(&path) || !self.in_sources(&path)? {
                continue;
            }
            let Some(source) = self.source(path)? else { continue };
            if address(&source.front)?.is_some_and(|address| address == url) {
                held.push(source);
            }
        }
        Ok(held)
    }

    fn candidates(&self, sql: &str, value: &str) -> Result<Vec<String>, Reason> {
        self.reader
            .conn
            .prepare_cached(sql)
            .and_then(|mut statement| statement.query_map([value], |row| row.get(0))?.collect())
            .map_err(self.reader.fail(Reason::StoreError))
    }

    /// Whether the page is one of the captured Sources (`vault.in_append_only_tree`). One whose path Python may read as
    /// another file, or that is released only with the signed container it came from, refuses.
    fn in_sources(&self, path: &str) -> Result<bool, Reason> {
        let fold = |name: &str| fold::casefold(name).ok_or(Reason::PageUnported);
        let same = |name: &str, other: &str| Ok(fold(name)? == fold(other)?);
        let managed = self.reader.state.vault.managed_prefix.trim_end_matches('/');
        let (first, below) = path.split_once('/').unwrap_or((path, ""));
        // Without the name of the managed folder Python reads the path as one below it.
        let head = if same(first, managed)? { below.split('/').next().unwrap_or_default() } else { first };
        if !path.contains('\\') && !same(head, &self.state.sources)? {
            return Ok(false);
        }
        let folded = fold(path)?;
        if plain_path(path) && !folded.contains(".asice.documents/") { Ok(true) } else { Err(Reason::PageUnported) }
    }

    /// `raw_protection.marked` for a path of `in_sources`.
    fn protected(&self, path: &str) -> Result<bool, Reason> {
        let folded = fold::casefold(path).ok_or(Reason::PageUnported)?;
        Ok(folded.split('/').any(|name| name.starts_with(&self.state.protected_prefix)))
    }

    /// What the page at `path` holds now (`duplicates.readable_page`). None when it holds nothing or has no identity.
    fn source(&self, path: String) -> Result<Option<Source>, Reason> {
        self.reader.control.stop_reason().map_or(Ok(()), Err)?;
        let row: Option<(Vec<u8>, String, i64)> = self
            .reader
            .conn
            .prepare_cached("SELECT body, sha256, revision FROM store_pages WHERE path = ?")
            .and_then(|mut statement| {
                statement.query_row([&path], |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?))).optional()
            })
            .map_err(self.reader.fail(Reason::StoreError))?;
        // A row without its page is a file outside the store: Python reads that one from the disk.
        let (bytes, stamp, revision) = row.ok_or(Reason::PageUnported)?;
        if sha256::hex_digest(&bytes) != stamp {
            return Err(Reason::PageUnported);
        }
        let text = String::from_utf8(bytes).map_err(|_| Reason::PageUnported)?;
        let (front, body) = self.front(&text)?;
        let retired = match front.get("status") {
            Some(Y::Str(status)) => fold::casefold(status).is_some_and(|status| self.state.retired.contains(&status)),
            _ => false,
        };
        // A session's recap is revised in place, so its text is no captured payload.
        if retired || front.get("episode").is_some() {
            return Ok(None);
        }
        let present = |key: &str| front.get(key).filter(|value| **value != Y::Null);
        let original = match (present("evidence_file"), present("binary_sha256")) {
            (None, None) => {
                let holds = if front.get("original_sha256").is_some() {
                    fenced_capture(&text, &self.state.capture_heading).is_some()
                } else {
                    body.contains(&format!("\n{}\n", self.state.capture_heading))
                };
                if !holds {
                    return Ok(None);
                }
                None
            }
            (Some(Y::Str(path)), Some(Y::Str(sha256))) if !path.is_empty() && is_sha256(sha256) => {
                Some(Original { path: path.clone(), sha256: sha256.clone() })
            }
            _ => return Ok(None),
        };
        let Identity::Valid(id) = read::identity(&front, &self.reader.state.names.identity_keys)? else {
            return Ok(None);
        };
        let protected = self.protected(&path)?;
        let reference = format!("{}{id}", self.reader.state.names.ref_prefix);
        Ok(Some(Source { path, reference, revision, front, protected, original }))
    }

    /// The header and the body of a page. Python must read the same, and must need nothing else to release the page.
    fn front<'t>(&self, text: &'t str) -> Result<(Y, &'t str), Reason> {
        let (header, body) = read::split_frontmatter(text).ok_or(Reason::PageUnported)?;
        if !read::plain_text(header) || body.starts_with('\r') {
            return Err(Reason::PageUnported);
        }
        let front = yaml::parse_while(header, &|| !self.reader.control.late())
            .map_err(|_| self.reader.control.stop_reason().unwrap_or(Reason::PageUnported))?;
        // A page from a signed container is released only with that container.
        if front.get("container_member").is_some() {
            return Err(Reason::PageUnported);
        }
        Ok((front, body))
    }

    /// One entry of `sources`.
    fn shown(&self, source: &Source) -> Result<J, Reason> {
        let keeps_original = source.original.is_some();
        let full_text = match source.front.get("document_form") {
            Some(Y::Str(form)) => {
                self.state.full_texts.contains(&fold::casefold(read::py_strip(form)).ok_or(Reason::PageUnported)?)
            }
            _ => false,
        };
        Ok(J::obj([
            ("ref", J::str(&source.reference)),
            ("path", J::str(&source.path)),
            ("title", J::Str(python_text(source.front.get("title"))?)),
            ("captured", J::Str(python_text(source.front.get("captured"))?)),
            ("raw_protected", J::Bool(source.protected)),
            ("keeps_original", J::Bool(keeps_original)),
            ("holds_content", J::Bool(keeps_original || full_text)),
        ]))
    }
}

/// The canonical form of the address that a page's own header states.
fn address(front: &Y) -> Result<Option<String>, Reason> {
    let Some(Y::Str(address)) = front.get("url") else { return Ok(None) };
    // Python drops a line break or a tab inside an address before it reads the scheme.
    if address.contains(|c: char| c.is_ascii_control()) {
        return Err(Reason::PageUnported);
    }
    url::canonical_url(address).map_err(|_| Reason::PageUnported)
}

/// Whether Python opens the file of exactly this name: it reads names in their NFKC form, a quoted character as the one
/// it stands for, and a backslash as a slash, and it keeps names with a dot in front for itself.
fn plain_path(path: &str) -> bool {
    let hex = |at: Option<&u8>| at.is_some_and(u8::is_ascii_hexdigit);
    let quoted = |name: &[u8]| {
        (0..name.len()).any(|at| name[at] == b'%' && hex(name.get(at + 1)) && hex(name.get(at + 2)))
    };
    let plain = |name: &str| {
        !name.is_empty()
            && !name.starts_with(|c: char| c == '.' || c.is_whitespace())
            && !name.ends_with(|c: char| c == '.' || c.is_whitespace())
            && !name.contains(|c: char| c.is_control() || matches!(c, '\\' | ':'))
            && !quoted(name.as_bytes())
    };
    path.split('/').all(plain) && fold::nfkc(path).as_deref() == Some(path)
}

/// `str(value or "")` of a header's value. One whose text this port cannot give exactly refuses.
fn python_text(value: Option<&Y>) -> Result<String, Reason> {
    Ok(match value {
        None | Some(Y::Null | Y::Bool(false) | Y::Int(0)) => String::new(),
        Some(Y::Str(text)) => text.clone(),
        Some(Y::Bool(true)) => "True".to_owned(),
        Some(Y::Int(number)) => number.to_string(),
        // `str(datetime)` parts the date from the time by a space and names no zone by a letter.
        Some(Y::Time(moment)) => {
            let moment = moment.replacen('T', " ", 1);
            moment.strip_suffix('Z').map_or(moment.clone(), |moment| format!("{moment}+00:00"))
        }
        Some(Y::Seq(items)) if items.is_empty() => String::new(),
        Some(Y::Map(entries)) if entries.is_empty() => String::new(),
        Some(Y::Float(_) | Y::Seq(_) | Y::Map(_)) => return Err(Reason::PageUnported),
    })
}

/// `originals.is_sha256`.
fn is_sha256(value: &str) -> bool {
    value.len() == 64 && value.bytes().all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
}

/// `source_coverage.fenced_capture`: the text that an imported text Source keeps between two fences. The last line of
/// the page is the closing one, a run of backticks that the text does not hold.
fn fenced_capture<'t>(page: &'t str, heading: &str) -> Option<&'t str> {
    let head = page.strip_suffix('\n')?;
    let above = head.trim_end_matches('`');
    let fence = &head[above.len()..];
    let above = above.strip_suffix('\n').filter(|_| fence.len() >= 3)?;
    let opening = format!("\n{heading}\n\n{fence}\n");
    let text = &above[above.rfind(&opening)? + opening.len()..];
    // `source_coverage.fence_for`: the shortest run of at least three that the text does not hold.
    let shortest = !text.contains(fence) && (fence.len() == 3 || text.contains(&fence[1..]));
    shortest.then_some(text)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_value_has_the_text_that_python_gives_it() {
        for (written, text) in [
            ("2026-01-02", "2026-01-02"),
            ("2026-12-21T16:16:46Z", "2026-12-21 16:16:46+00:00"),
            ("2026-12-21 16:16:46.5+02:00", "2026-12-21 16:16:46.500000+02:00"),
            ("2026-12-21T10:00:00", "2026-12-21 10:00:00"),
            ("1984", "1984"),
            ("0", ""),
            ("yes", "True"),
            ("no", ""),
            ("~", ""),
            ("[]", ""),
            ("'Tide  table'", "Tide  table"),
        ] {
            let front = yaml::parse(&format!("title: {written}")).unwrap();
            assert_eq!(python_text(front.get("title")), Ok(text.to_owned()), "{written}");
        }
        for unported in ["1.5", "[a]", "{a: 1}"] {
            let front = yaml::parse(&format!("title: {unported}")).unwrap();
            assert_eq!(python_text(front.get("title")), Err(Reason::PageUnported), "{unported}");
        }
    }

    #[test]
    fn a_fenced_text_comes_back_only_from_between_its_own_fences() {
        let page = |fence: &str, text: &str| format!("---\nurl: a\n---\n\n## Capture\n\n{fence}\n{text}\n{fence}\n");
        let captured = |page: &str| fenced_capture(page, "## Capture").map(str::to_owned);
        assert_eq!(captured(&page("```", "low\r\ntide")), Some("low\r\ntide".to_owned()));
        assert_eq!(captured(&page("```", "")), Some(String::new()));
        assert_eq!(captured(&page("````", "a ``` b")), Some("a ``` b".to_owned()));
        assert_eq!(captured(&page("````", "a b")), None, "a fence longer than the text needs");
        assert_eq!(captured(&page("``", "a")), None, "no fence");
        assert_eq!(captured(page("```", "a").trim_end()), None, "no last line end");
        assert_eq!(captured("## Notes\n\n```\na\n```\n"), None, "no heading");
    }
}
