//! Source cards whose pointer names no file, or a file of another size (`audit._check_source_pointers`,
//! `source_pointers.py`).

use std::collections::HashMap;

use crate::audit::corpus::{self, Corpus, Entry, Page};
use crate::audit::finding::{Finding, Outcome};
use crate::fold;
use crate::json::J;
use crate::protocol::Reason;
use crate::read::py_strip;
use crate::recall;
use crate::review::markdown::Code;
use crate::yaml::Y;

use super::{fill, selects, Rules};

const BODY: &str = "body";
const MISSING: &str = "missing";
const SIZE: &str = "size";
const OUTSIDE: &str = "outside_vault";
const UNREADABLE: &str = "unreadable";

pub fn check(corpus: &Corpus, rules: &Rules) -> Result<Outcome, Reason> {
    if rules.offloaded {
        // Python asks the configured store for an original that is not in the vault.
        return Err(Reason::NotPorted);
    }
    let inspector = Inspector { corpus, rules, names: Default::default() };
    let mut findings = Vec::new();
    for page in corpus.pages()? {
        corpus.live()?;
        let Some(tree) = inspector.tree(&page.path)? else { continue };
        if !selects(&rules.types.captured, &page.front)? {
            continue;
        }
        if !corpus.single_ends(&page.path)? {
            return Err(Reason::PageUnported);
        }
        for (field, recorded, problem) in inspector.drifts(page)? {
            let candidate = if problem == MISSING { inspector.candidate(&recorded)? } else { None };
            let fix = inspector.fix(page, tree, &field, &recorded, problem, candidate.as_deref())?;
            let said = rules.problems.get(problem).ok_or(Reason::RegistrySkew)?;
            findings.push(Finding {
                category: "source_pointer_drift",
                severity: "warn",
                path: page.path.clone(),
                detail: format!("{field} names {recorded}: {said}"),
                proposed_fix: Some(fix),
                paths: std::iter::once(recorded.clone()).chain(candidate.clone()).collect(),
                meta: Some(J::obj([
                    ("field", J::Str(field)),
                    ("recorded_path", J::Str(recorded)),
                    ("problem", J::str(problem)),
                    ("candidate_path", candidate.map_or(J::Null, J::Str)),
                ])),
                decided_by: Vec::new(),
            });
        }
    }
    Ok(Outcome { findings, ..Outcome::default() })
}

struct Inspector<'a> {
    corpus: &'a Corpus<'a>,
    rules: &'a Rules,
    /// The files of each tree by their names.
    names: std::cell::RefCell<HashMap<String, HashMap<String, Vec<String>>>>,
}

type Drift = (String, String, &'static str);

impl Inspector<'_> {
    /// `vault.in_append_only_tree`: the folder of captured material that a path is in, however its case is written.
    fn tree(&self, path: &str) -> Result<Option<&str>, Reason> {
        let path = path.replace('\\', "/");
        let mut parts = path.split('/');
        let mut head = parts.next().unwrap_or_default();
        let managed = self.corpus.prefix().trim_end_matches('/');
        let same = |one: &str, other: &str| -> Result<bool, Reason> {
            let fold = |text: &str| fold::casefold(text).ok_or(Reason::NameUnresolved);
            Ok(fold(one)? == fold(other)?)
        };
        if !managed.is_empty() && same(head, managed)? {
            head = parts.next().unwrap_or_default();
        }
        for tree in &self.rules.captured {
            if same(head, tree.trim_end_matches('/'))? {
                return Ok(Some(tree));
            }
        }
        Ok(None)
    }

    /// `Inspector.inspect_card`: each pointer that does not hold, with its field and what is wrong.
    fn drifts(&self, page: &Page) -> Result<Vec<Drift>, Reason> {
        let written = |value: Option<&Y>| match value {
            Some(Y::Str(path)) if !path.is_empty() => Some(path.clone()),
            _ => None,
        };
        let mut pointers: Vec<(String, String, Option<&Y>)> = Vec::new();
        for name in &self.rules.pointers {
            if let Some(path) = written(page.front.get(name)) {
                pointers.push((name.clone(), path, page.front.get("binary_size")));
            }
        }
        for name in &self.rules.descriptors {
            let block = page.front.get(name).filter(|block| matches!(block, Y::Map(_)));
            if let Some(path) = written(block.and_then(|block| block.get(&self.rules.descriptor_path))) {
                let size = block.filter(|_| *name == self.rules.sized_descriptor).and_then(|block| block.get("artifact_size"));
                pointers.push((format!("{name}.{}", self.rules.descriptor_path), path, size));
            }
        }
        if pointers.is_empty() {
            pointers.extend(self.cited(&page.body)?.into_iter().map(|path| (BODY.to_owned(), path, None)));
        }
        let mut drifts = Vec::new();
        for (field, path, recorded) in pointers {
            let problem = match self.locate(&path)? {
                Err(problem) => Some(problem),
                Ok(size) => match recorded {
                    Some(Y::Int(recorded)) if u64::try_from(*recorded) != Ok(size) => Some(SIZE),
                    // The parser gives a whole number beyond its range as another kind.
                    Some(Y::Float(_)) => return Err(Reason::PageUnported),
                    _ => None,
                },
            };
            if let Some(problem) = problem {
                drifts.push((field, path, problem));
            }
        }
        Ok(drifts)
    }

    /// `source_pointers.body_citations`: the files of captured material that a body names in inline code.
    fn cited(&self, body: &str) -> Result<Vec<String>, Reason> {
        let heads: Vec<String> =
            self.rules.captured.iter().map(|tree| format!("{}{tree}", self.corpus.prefix())).collect();
        if !body.contains('`') || !heads.iter().any(|head| body.contains(head.as_str())) {
            return Ok(Vec::new());
        }
        let code = Code::of(body)?;
        if code.unsure.iter().any(|(start, end)| heads.iter().any(|head| body[*start..*end].contains(head.as_str()))) {
            return Err(Reason::PageUnported);
        }
        let mut cited: Vec<String> = Vec::new();
        for (start, end) in code.spans {
            let whole = &body[start..end];
            if !heads.iter().any(|head| whole.contains(head.as_str())) {
                continue;
            }
            let ticks = whole.bytes().take_while(|byte| *byte == b'`').count();
            let first = whole.lines().next().unwrap_or_default();
            if ticks == 0 || (ticks > 2 && !first[ticks..].contains('`')) {
                // An indented block starts with its text or its indent, and only a fence has a first line without an end.
                let before = &body[body[..start].rfind('\n').map_or(0, |at| at + 1)..start];
                if ticks > 2 && !before.trim_matches([' ', '>']).is_empty() {
                    return Err(Reason::PageUnported);
                }
                continue;
            }
            let before = &body[body[..start].rfind('\n').map_or(0, |at| at + 1)..start];
            // A line of an indented block can be nothing but a span. A quote or a list can cut into one of two lines.
            if whole.contains('\n') || (before.trim_matches([' ', '\t']).is_empty() && before.len() > 3) || before.contains('\t') {
                return Err(Reason::PageUnported);
            }
            let mut named = py_strip(&whole[ticks..whole.len() - ticks]);
            if let Some((path, line)) = named.rsplit_once(':') {
                if !line.is_empty() && line.bytes().all(|digit| digit.is_ascii_digit()) {
                    named = path;
                }
            }
            let name = named.rsplit('/').find(|part| !part.is_empty() && *part != ".").unwrap_or_default();
            if heads.iter().any(|head| named.starts_with(head.as_str()))
                && !corpus::split_suffix(name).1.is_empty()
                && !named.ends_with('/')
                && !cited.iter().any(|other| other == named)
            {
                cited.push(named.to_owned());
            }
        }
        Ok(cited)
    }

    /// `source_pointers.locate`: the size of the plain file at a path, or what is wrong with it.
    fn locate(&self, path: &str) -> Result<Result<u64, &'static str>, Reason> {
        // Python opens a path by the plain form of its letters, and a name that Windows reads otherwise is reserved.
        if path == "." || path.contains(['\\', ':', '~']) || path.chars().any(char::is_control) {
            return Err(Reason::NameUnresolved);
        }
        if path.split('/').any(|part| matches!(part, "" | "." | "..")) {
            return Ok(Err(OUTSIDE));
        }
        if path.split('/').any(|part| part.ends_with([' ', '.'])) || fold::nfkc(path).as_deref() != Some(path) {
            return Err(Reason::NameUnresolved);
        }
        if self.corpus.reserved(path)? {
            return Ok(Err(UNREADABLE));
        }
        let mut above = path;
        while let Some((folder, _)) = above.rsplit_once('/') {
            above = folder;
            match self.corpus.entry(folder)? {
                Entry::Folder => break,
                Entry::Nothing => {}
                Entry::File => return Err(Reason::VaultLayout),
            }
        }
        match self.corpus.entry(path)? {
            Entry::Nothing => Ok(Err(MISSING)),
            Entry::Folder => Ok(Err(UNREADABLE)),
            Entry::File => self.corpus.size(path).map(Ok),
        }
    }

    /// `Inspector.candidate`: the one other file of the tree with the name of the lost one.
    fn candidate(&self, recorded: &str) -> Result<Option<String>, Reason> {
        let Some(tree) = self.tree(recorded)? else { return Ok(None) };
        if !self.names.borrow().contains_key(tree) {
            let mut names: HashMap<String, Vec<String>> = HashMap::new();
            let mut open = vec![format!("{}{}", self.corpus.prefix(), tree.trim_end_matches('/'))];
            while let Some(folder) = open.pop() {
                self.corpus.live()?;
                for name in self.corpus.names_in(&folder)? {
                    let path = format!("{folder}/{name}");
                    match self.corpus.entry(&path)? {
                        Entry::Folder if !self.corpus.reader.state.scan_skip.names.contains(&name) => open.push(path),
                        Entry::File => names.entry(name).or_default().push(path),
                        _ => {}
                    }
                }
            }
            self.names.borrow_mut().insert(tree.to_owned(), names);
        }
        let names = self.names.borrow();
        let mut found = Vec::new();
        for path in names[tree].get(corpus::leaf(recorded)).into_iter().flatten() {
            if path != recorded && self.locate(path)?.is_ok() {
                found.push(path.clone());
            }
        }
        Ok(found.pop().filter(|_| found.is_empty()))
    }

    /// `source_pointers.bound`: whether the card follows its file by name.
    fn bound(&self, card: &str, field: &str, recorded: &str, outside: bool) -> Result<bool, Reason> {
        if field.contains('.') {
            return Ok(true);
        }
        if outside {
            return Ok(false);
        }
        // A protected original has a rule of its own.
        if recorded.contains('%') || recorded.to_lowercase().contains(&self.rules.protected) {
            return Err(Reason::PageUnported);
        }
        if card == format!("{recorded}.md") {
            return Ok(true);
        }
        let markdown = recorded.len() >= 3
            && recorded.is_char_boundary(recorded.len() - 3)
            && recorded[recorded.len() - 3..].eq_ignore_ascii_case(".md");
        Ok(markdown && card == format!("{}{}", &recorded[..recorded.len() - 3], self.rules.notes_suffix))
    }

    /// `audit._source_pointer_fix`.
    fn fix(
        &self,
        page: &Page,
        tree: &str,
        field: &str,
        recorded: &str,
        problem: &str,
        candidate: Option<&str>,
    ) -> Result<String, Reason> {
        let spelled = |path: &str| {
            let mut text = String::new();
            recall::spell(&J::str(path), &mut text).map_err(|_| Reason::PageUnported)?;
            Ok::<String, Reason>(text)
        };
        let calls = self.rules.pointer_calls.as_ref().ok_or(Reason::NotPorted)?;
        let repointable = tree == self.rules.sources && !self.bound(&page.path, field, recorded, problem == OUTSIDE)?;
        let mut values = HashMap::from([("card", spelled(&page.path)?), ("recorded", spelled(recorded)?)]);
        if let Some(candidate) = candidate {
            values.insert("candidate", spelled(candidate)?);
            return fill(if repointable { &calls.repoint } else { &calls.move_back }, &values);
        }
        let repoint = fill(&calls.repoint_unknown, &values)?;
        if problem == OUTSIDE {
            return Ok(match repointable {
                true => format!("Point the card at where its bytes are now with {repoint}."),
                false => "No governed step repoints this card, and its pointer leaves the vault.".to_owned(),
            });
        }
        let restore = format!("Put the card's own bytes back as a plain file at {}", values["recorded"]);
        Ok(match repointable {
            true => format!("{restore}, or point the card at where its bytes are now with {repoint}."),
            false => format!("{restore}."),
        })
    }
}
