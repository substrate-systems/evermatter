//! The generated pages of a collection's history, as Python renders them for a vault with an empty policy
//! (`history.PageContext.render_many`, `history._render`).
//!
//! A collection has a main page with its newest events and, once it has more, numbered pages for the older ones. A
//! numbered page counts from the oldest event, so a save changes the main page and the last numbered one, and no other.
//! Each event shows when it was saved, by which operation, why, the times that its rows state, and the page that each
//! of its rows has now.
//!
//! The whole history is read in one pass from the oldest event on, whatever pages are asked for, because what an event
//! before a page counts for decides where the page starts. The pass keeps the events of one page and of the main page,
//! and of a finished page only the digest of its bytes. Two pages with one SHA-256 are the same page, which is how
//! Python's own inspection compares them.
//!
//! # What is refused
//!
//! The caller has made sure that the policy is empty, that no path is tombstoned and that the access rules withhold
//! nothing (`read::governance_inert`). Then Python shows every event of the current rows. What it could still decide in
//! another way goes back: a history that does not prove, an imported event, a type whose rows are the owner's by
//! default, a row or a manifest with sensitivity classes or with metadata that Python calls invalid, a row without a
//! page, and a receipt of another form.

use std::collections::{HashSet, VecDeque};

use rusqlite::{Connection, OptionalExtension};

use crate::collection::proof;
use crate::json::J;
use crate::protocol::Reason;
use crate::sha256;
use crate::store::Control;

/// The refusal of a history that this port does not render for sure as Python does.
const UNPROVEN: Reason = Reason::CollectionShape;

/// `history.MAIN_ENTRIES` and `history.PAGE_ENTRIES`: the most events of the main page and of a numbered one.
const MAIN_ENTRIES: usize = 200;
const PAGE_ENTRIES: usize = 500;

/// How many transactions one statement reads the effects of (`PageContext.events`).
const BATCH: usize = 64;

/// The digest of each page of one collection's history.
#[derive(Debug, PartialEq)]
pub(crate) struct Pages {
    main: (String, String),
    /// The numbered pages, from the first on.
    numbered: Vec<(String, String)>,
}

impl Pages {
    /// The digest of the page at a path. None where the history has no such page (`PageContext.exists`).
    pub(crate) fn digest(&self, path: &str) -> Option<&str> {
        std::iter::once(&self.main).chain(&self.numbered).find(|(page, _)| page == path).map(|(_, digest)| digest.as_str())
    }
}

/// One history on one read transaction. `controls` are the operations that no page shows
/// (`mutation_terminal.CONTROL_OPERATIONS`).
pub(crate) struct History<'a> {
    pub(crate) conn: &'a Connection,
    pub(crate) control: &'a Control,
    pub(crate) controls: &'a [String],
    pub(crate) store: &'a proof::Identity,
}

/// Where the pages of a collection's rows are, and what each row must say of its release.
struct Subject {
    folder: String,
    /// The one page of every row, for a collection whose rows have none of their own.
    shared: Option<String>,
    projects: Vec<String>,
}

struct Txn {
    id: i64,
    at: String,
    operation: String,
    why: String,
    receipt: String,
}

/// What one effect says of its row: whether there is one still, its page and its metadata.
type Effect = (bool, Option<String>, Option<String>);

impl History<'_> {
    fn failed(&self, _error: rusqlite::Error) -> Reason {
        self.control.refusal(Reason::StoreError)
    }

    fn live(&self) -> Result<(), Reason> {
        self.control.stop_reason().map_or(Ok(()), Err)
    }

    /// Every page of the collection's history, once the history is proved.
    pub(crate) fn pages(&self, id: &str) -> Result<Pages, Reason> {
        let subject = self.subject(id)?;
        let proof =
            proof::Proof { conn: self.conn, control: self.control, controls: self.controls, broken: UNPROVEN };
        proof.verify(&proof::PROOFS, self.store, id, &[])?;
        let mut pages = Paginator::new(subject.folder.clone());
        let mut known = HashSet::new();
        let mut after = 0;
        loop {
            self.live()?;
            let batch = self.batch(id, after)?;
            let Some(last) = batch.last().map(|(txn, _)| txn.id) else { break };
            let mut effects = self.effects(id, after, last)?.into_iter().peekable();
            for (txn, shows) in &batch {
                let mut mine = Vec::new();
                while let Some((_, effect)) = effects.next_if(|(txn_id, _)| *txn_id == txn.id) {
                    mine.push(effect);
                }
                if *shows {
                    if let Some(event) = project(txn, mine, &subject, &mut known).ok_or(UNPROVEN)? {
                        pages.push(event);
                    }
                }
            }
            after = last;
        }
        Ok(pages.finish())
    }

    /// The contract that decides the collection's rows (`governance._subject_contract`), and the page of a row
    /// (`PageContext._subject`).
    fn subject(&self, id: &str) -> Result<Subject, Reason> {
        type Found = (String, String, String, String, Option<String>, Option<String>);
        let found: Option<Found> = self
            .conn
            .query_row(
                "SELECT c.manifest_path,c.source_path,c.layout,c.view_mode,m.governance_json,\
                 json_extract(t.declaration_json,'$.default_audience') FROM collections c JOIN collection_manifests m \
                 ON m.collection_id=c.collection_id AND m.manifest_version=c.manifest_version \
                 JOIN collection_type_versions t ON t.name=c.type_name AND t.version=c.type_version \
                 WHERE c.collection_id=?",
                [id],
                |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?, row.get(4)?, row.get(5)?)),
            )
            .optional()
            .map_err(|error| self.failed(error))?;
        let (path, source, layout, view_mode, metadata, audience) = found.ok_or(UNPROVEN)?;
        // The other audience is the owner's, whose rows no shared page shows (`governance.subject_policy`).
        if audience.as_deref() != Some("policy") {
            return Err(UNPROVEN);
        }
        let projects = metadata.as_deref().and_then(projects).ok_or(UNPROVEN)?;
        let folder = path.rsplit_once('/').map_or(String::new(), |(folder, _)| format!("{folder}/"));
        let shared = match (view_mode.as_str(), layout.as_str()) {
            ("summary", _) => Some(path),
            (_, "markdown-log") => Some(source),
            _ => None,
        };
        Ok(Subject { folder, shared, projects })
    }

    /// The next transactions of the collection, oldest first, each with whether it can be an event of a page.
    fn batch(&self, id: &str, after: i64) -> Result<Vec<(Txn, bool)>, Reason> {
        let mut statement = self
            .conn
            .prepare_cached(
                "SELECT txn_id,committed_at,operation,profile_operation,why,receipt_json,legacy_event_json IS NOT NULL \
                 FROM txns WHERE collection_id=? AND txn_id>? ORDER BY txn_id LIMIT ?",
            )
            .map_err(|error| self.failed(error))?;
        let read = |row: &rusqlite::Row| {
            let (operation, profile): (String, Option<String>) = (row.get(2)?, row.get(3)?);
            let shows = !self.controls.contains(&operation);
            let txn = Txn {
                id: row.get(0)?,
                at: row.get(1)?,
                operation: profile.filter(|name| !name.is_empty()).unwrap_or(operation),
                why: row.get(4)?,
                receipt: row.get(5)?,
            };
            Ok((txn, shows, row.get::<_, bool>(6)?))
        };
        let found: Vec<(Txn, bool, bool)> = statement
            .query_map((id, after, BATCH as i64), read)
            .and_then(Iterator::collect)
            .map_err(|error| self.failed(error))?;
        // The proof refuses an imported event as well.
        if found.iter().any(|(_, _, imported)| *imported) {
            return Err(UNPROVEN);
        }
        Ok(found.into_iter().map(|(txn, shows, _)| (txn, shows)).collect())
    }

    /// The effects of the transactions after `after`, up to `last`, in the order of the transactions and then their own.
    fn effects(&self, id: &str, after: i64, last: i64) -> Result<Vec<(i64, Effect)>, Reason> {
        const LOOK_EVERY: usize = 128;
        let mut statement = self
            .conn
            .prepare_cached(
                "SELECT e.txn_id,i.row_id IS NOT NULL,i.view_path,i.governance_json \
                 FROM txns t CROSS JOIN audit_effects e ON e.txn_id=t.txn_id LEFT JOIN item_rows i ON i.row_id=e.row_id \
                 WHERE t.collection_id=? AND t.txn_id>? AND t.txn_id<=? ORDER BY t.txn_id,e.ordinal",
            )
            .map_err(|error| self.failed(error))?;
        let mut rows = statement.query((id, after, last)).map_err(|error| self.failed(error))?;
        let mut found = Vec::new();
        while let Some(row) = rows.next().map_err(|error| self.failed(error))? {
            if found.len() % LOOK_EVERY == LOOK_EVERY - 1 {
                self.live()?;
            }
            let read = || Ok((row.get(0)?, (row.get(1)?, row.get(2)?, row.get(3)?)));
            found.push(read().map_err(|error| self.failed(error))?);
        }
        Ok(found)
    }
}

/// The projects of a row's or a manifest's metadata, where Python reads it (`governance._metadata`) and it names no
/// sensitivity class.
fn projects(text: &str) -> Option<Vec<String>> {
    let value = J::from_canonical(text)?;
    let J::Obj(members) = &value else { return None };
    if members.len() != 3 {
        return None;
    }
    let list = |name: &str| -> Option<Vec<String>> {
        let J::Arr(items) = value.get(name)? else { return None };
        let items: Vec<String> = items
            .iter()
            .map(|item| match item {
                J::Str(text) if text.to_lowercase() == *text => Some(text.clone()),
                _ => None,
            })
            .collect::<Option<_>>()?;
        items.is_sorted_by(|one, next| one < next).then_some(items)
    };
    list("tags")?;
    list("classes")?;
    list("projects")
}

/// The text of one event on its page, `Some(None)` for one that no page shows, and None for one that goes back
/// (`PageContext._project`, and the part of `history._render` for an event).
fn project(txn: &Txn, effects: Vec<Effect>, subject: &Subject, known: &mut HashSet<String>) -> Option<Option<String>> {
    /// The rows of a collection share a few texts of metadata.
    const MOST_KNOWN: usize = 256;
    let receipt = J::from_canonical(&txn.receipt)?;
    if !matches!(receipt, J::Obj(_)) || !texts(receipt.get("affected_paths")) {
        return None;
    }
    let touched = !effects.is_empty();
    let (mut paths, mut omitted) = (Vec::new(), false);
    for (stands, view, metadata) in effects {
        if !stands {
            omitted = true;
            continue;
        }
        let metadata = metadata?;
        if !known.contains(&metadata) {
            if projects(&metadata)? != subject.projects {
                return None;
            }
            if known.len() >= MOST_KNOWN {
                known.clear();
            }
            known.insert(metadata);
        }
        paths.push(match &subject.shared {
            Some(path) => path.clone(),
            None => view?,
        });
    }
    if touched && paths.is_empty() {
        return Some(None);
    }
    let mut text = format!("## {} {}\n\nActor: agent\n\n", txn.at, txn.operation);
    if !omitted {
        text.push_str(&format!("Reason: {}\n\n", txn.why.replace('\n', " ")));
        let stated = stated_times(&receipt)?;
        if !stated.is_empty() {
            text.push_str(&format!("Effective: {}\n\n", stated.join(", ")));
        }
    }
    for path in &paths {
        text.push_str(&format!("- [[{path}]]\n"));
    }
    if !paths.is_empty() {
        text.push('\n');
    }
    Some(Some(text))
}

/// Whether a member of a receipt is a list of texts, or is not there.
fn texts(value: Option<&J>) -> bool {
    match value {
        None => true,
        Some(J::Arr(items)) => items.iter().all(|item| matches!(item, J::Str(_))),
        Some(_) => false,
    }
}

/// `history._stated_times`: the times that the rows of a save state, each once and in order.
fn stated_times(receipt: &J) -> Option<Vec<String>> {
    let rows = match receipt.get("rows") {
        None | Some(J::Null) => &[],
        Some(J::Arr(rows)) => rows.as_slice(),
        Some(_) => return None,
    };
    let mut times = Vec::new();
    for block in receipt.get("timeline").into_iter().chain(rows) {
        // `timeline.STATED`
        if block.get("effective_basis") == Some(&J::str("stated")) {
            let Some(J::Str(at)) = block.get("effective_at") else { return None };
            times.push(at.clone());
        }
    }
    times.sort();
    times.dedup();
    Some(times)
}

/// Shares the events out over the pages (`PageContext._selections`, `PageContext._navigation`), oldest first.
struct Paginator {
    folder: String,
    /// The newest events, which the main page shows.
    newest: VecDeque<String>,
    /// The older events that no finished page holds.
    older: Vec<String>,
    numbered: Vec<(String, String)>,
}

impl Paginator {
    fn new(folder: String) -> Paginator {
        Paginator { folder, newest: VecDeque::new(), older: Vec::new(), numbered: Vec::new() }
    }

    fn page(&self, number: usize) -> String {
        format!("{}_history/{number:04}.md", self.folder)
    }

    fn main(&self) -> String {
        format!("{}_history.md", self.folder)
    }

    fn push(&mut self, event: String) {
        self.newest.push_back(event);
        if self.newest.len() > MAIN_ENTRIES {
            self.older.extend(self.newest.pop_front());
        }
        if self.older.len() == PAGE_ENTRIES {
            self.close();
        }
    }

    /// Finish the numbered page that the older events are on.
    fn close(&mut self) {
        let number = self.numbered.len() + 1;
        let mut navigation = vec![(self.main(), "Latest history")];
        if number > 1 {
            navigation.push((self.page(number - 1), "Older history"));
        }
        let older = std::mem::take(&mut self.older);
        self.numbered.push((self.page(number), digest(&navigation, older.iter().rev())));
    }

    fn finish(mut self) -> Pages {
        if !self.older.is_empty() {
            self.close();
        }
        let last = self.numbered.last().map(|(page, _)| (page.clone(), "Older history"));
        let navigation: Vec<_> = last.into_iter().collect();
        Pages { main: (self.main(), digest(&navigation, self.newest.iter().rev())), numbered: self.numbered }
    }
}

/// The digest of a page with these links and these events, newest first (`history._render`).
fn digest<'e>(navigation: &[(String, &str)], events: impl Iterator<Item = &'e String>) -> String {
    sha256::hex_digest(render(navigation, events).as_bytes())
}

fn render<'e>(navigation: &[(String, &str)], events: impl Iterator<Item = &'e String>) -> String {
    let mut text = String::from("# Collection history\n\nGenerated history. Changes to this page are replaced.\n\n");
    for (path, label) in navigation {
        text.push_str(&format!("[[{path}|{label}]]\n\n"));
    }
    events.for_each(|event| text.push_str(event));
    // Python joins the lines, so the last one has no end.
    text.pop();
    text
}

#[cfg(test)]
mod tests {
    use super::*;

    const PLAIN: &str = r#"{"classes":[],"projects":["boats"],"tags":[]}"#;

    fn subject(shared: Option<&str>) -> Subject {
        Subject { folder: "Records/Tools/".into(), shared: shared.map(str::to_owned), projects: vec!["boats".into()] }
    }

    fn txn(why: &str, receipt: &str) -> Txn {
        Txn { id: 1, at: "2026-01-02T03:04:05Z".into(), operation: "append".into(), why: why.into(), receipt: receipt.into() }
    }

    fn row(path: &str) -> Effect {
        (true, Some(path.into()), Some(PLAIN.into()))
    }

    fn shown(txn: &Txn, effects: Vec<Effect>, shared: Option<&str>) -> Option<Option<String>> {
        project(txn, effects, &subject(shared), &mut HashSet::new())
    }

    #[test]
    fn an_event_shows_its_reason_its_times_and_the_page_of_each_row() {
        let receipt = r#"{"rows":[{"effective_at":"2026-01-01","effective_basis":"stated"},{"effective_at":"2025-12-31","effective_basis":"stated"},{"effective_at":"2024","effective_basis":"written"}],"timeline":{"effective_at":"2026-01-01","effective_basis":"stated"}}"#;
        let event = txn("one\ntwo\r\tthree", receipt);
        let head = "## 2026-01-02T03:04:05Z append\n\nActor: agent\n\n";
        let told = "Reason: one two\r\tthree\n\nEffective: 2025-12-31, 2026-01-01\n\n";
        assert_eq!(shown(&event, vec![row("a.md"), row("a.md")], None), Some(Some(format!("{head}{told}- [[a.md]]\n- [[a.md]]\n\n"))));
        assert_eq!(shown(&event, vec![], None), Some(Some(format!("{head}{told}"))));
        assert_eq!(shown(&event, vec![row("a.md")], Some("Log.md")), Some(Some(format!("{head}{told}- [[Log.md]]\n\n"))));
        // A row that is gone takes the reason and the times with it, and an event without any row is none.
        let gone = || (false, None, None);
        assert_eq!(shown(&event, vec![gone(), row("a.md")], None), Some(Some(format!("{head}- [[a.md]]\n\n"))));
        assert_eq!(shown(&event, vec![gone()], None), Some(None));
    }

    #[test]
    fn what_python_could_decide_in_another_way_goes_back() {
        let event = txn("why", "{}");
        let with = |metadata: &str| vec![(true, Some("a.md".to_owned()), Some(metadata.to_owned()))];
        assert!(shown(&event, with(PLAIN), None).is_some());
        for metadata in [
            r#"{"classes":[],"projects":["other"],"tags":[]}"#,
            r#"{"classes":[],"projects":["boats"],"sensitivity":["deck-log"],"tags":[]}"#,
            r#"{"classes":[],"projects":["boats"],"tags":["b","a"]}"#,
            r#"{"classes":[],"projects":["boats"],"tags":["A"]}"#,
            r#"{"classes":[],"projects":["boats"]}"#,
            "[]",
        ] {
            assert_eq!(shown(&event, with(metadata), None), None, "{metadata}");
        }
        assert_eq!(shown(&event, vec![(true, None, Some(PLAIN.into()))], None), None);
        assert_eq!(shown(&event, vec![(true, Some("a.md".into()), None)], None), None);
        for receipt in [r#"{"rows":{}}"#, r#"{"affected_paths":[1]}"#, r#"{"timeline":{"effective_basis":"stated"}}"#, "[]"] {
            assert_eq!(shown(&txn("why", receipt), vec![row("a.md")], None), None, "{receipt}");
        }
    }

    #[test]
    fn a_numbered_page_counts_from_the_oldest_event_and_stays_as_it_is() {
        let pages = |count: usize| {
            let mut pages = Paginator::new("Tools/".into());
            (0..count).for_each(|number| pages.push(format!("{number}\n\n")));
            pages.finish()
        };
        let text = |links: &[(&str, &str)], numbers: std::ops::Range<usize>| {
            let links: Vec<_> = links.iter().map(|(path, label)| ((*path).to_owned(), *label)).collect();
            let events: Vec<String> = numbers.map(|number| format!("{number}\n\n")).collect();
            digest(&links, events.iter().rev())
        };
        let (main, first, second) = ("Tools/_history.md", "Tools/_history/0001.md", "Tools/_history/0002.md");
        assert_eq!(pages(0).digest(main), Some(text(&[], 0..0).as_str()));
        let full = pages(200);
        assert_eq!((full.digest(main), full.digest(first)), (Some(text(&[], 0..200).as_str()), None));
        let more = pages(201);
        assert_eq!(more.digest(main), Some(text(&[(first, "Older history")], 1..201).as_str()));
        assert_eq!(more.digest(first), Some(text(&[(main, "Latest history")], 0..1).as_str()));
        let (filled, two) = (pages(700), pages(701));
        assert_eq!((filled.digest(second), filled.digest(first)), (None, two.digest(first)));
        assert_eq!(two.digest(second), Some(text(&[(main, "Latest history"), (first, "Older history")], 500..501).as_str()));
        assert_eq!(two.digest(main), Some(text(&[(second, "Older history")], 501..701).as_str()));
        assert_eq!(two.digest("Tools/_history/1.md"), None);
    }
}
