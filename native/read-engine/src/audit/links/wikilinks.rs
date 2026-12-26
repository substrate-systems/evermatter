//! Links in the text of a page that name no page (`audit._check_wikilinks`).

use std::collections::{BTreeSet, HashMap, HashSet};

use crate::audit::corpus::{self, Corpus, Page, Title};
use crate::audit::finding::{Finding, Outcome};
use crate::fold;
use crate::json::J;
use crate::protocol::Reason;
use crate::read;
use crate::shown;

/// The names by which a link can mean a page of the vault.
struct Known<'a> {
    /// The vault path of each file less its `.md`, and the same below the managed root.
    full: HashSet<&'a str>,
    below: HashSet<&'a str>,
    stems: HashMap<&'a str, Vec<&'a str>>,
    titles: HashMap<&'a str, Vec<&'a str>>,
    /// The files whose title this port does not read, each with its header.
    unsure: Vec<(&'a str, &'a str)>,
}

impl<'a> Known<'a> {
    fn of(corpus: &'a Corpus<'_>) -> Result<Known<'a>, Reason> {
        let mut known = Known {
            full: HashSet::new(),
            below: HashSet::new(),
            stems: HashMap::new(),
            titles: HashMap::new(),
            unsure: Vec::new(),
        };
        for name in corpus.names()? {
            corpus.live()?;
            let path = name.path.as_str();
            let bare = path.strip_suffix(".md").unwrap_or(path);
            known.full.insert(bare);
            known.below.insert(corpus.below(bare));
            known.stems.entry(corpus::split_suffix(corpus::leaf(path)).0).or_default().push(path);
            match &name.title {
                Title::None => {}
                Title::Key(key) => known.titles.entry(key).or_default().push(path),
                Title::Unsure(header) => known.unsure.push((path, header)),
            }
        }
        Ok(known)
    }

    /// The pages that have the title of this key.
    fn titled(&self, key: &str) -> Result<&[&'a str], Reason> {
        if self.unsure.iter().any(|(path, header)| corpus::may_hold(key, path, header)) {
            return Err(Reason::PageUnported);
        }
        Ok(self.titles.get(key).map_or(&[], Vec::as_slice))
    }
}

/// What a link that names no single page is.
enum Fault {
    /// Nothing has this name yet.
    Forward,
    /// The link cannot mean a page, or it can mean one of these.
    Broken(Vec<String>),
}

pub fn check(corpus: &Corpus, wanted: &BTreeSet<String>) -> Result<Outcome, Reason> {
    let known = Known::of(corpus)?;
    // The same link stands on many pages.
    let mut met: HashMap<String, Option<Fault>> = HashMap::new();
    let mut findings = Vec::new();
    for page in corpus.pages()? {
        corpus.live()?;
        let mut signature = None;
        for target in targets(&page.body)? {
            if target.ends_with('/') {
                continue;
            }
            let named = read::py_strip(target.split('#').next().unwrap_or_default());
            if named.is_empty() {
                continue;
            }
            if !met.contains_key(named) {
                corpus.live()?;
                met.insert(named.to_owned(), fault(corpus, &known, named)?);
            }
            let (category, decided_by) = match &met[named] {
                None => continue,
                Some(Fault::Forward) => ("forward_reference", Vec::new()),
                Some(Fault::Broken(pages)) => ("broken_wikilink", pages.clone()),
            };
            if !wanted.contains(category) {
                continue;
            }
            let fixed = corpus.append_only(&page.path)?;
            findings.push(match category {
                "forward_reference" => {
                    if signature.is_none() {
                        signature = Some(page.signal_version());
                    }
                    forward(page, target, signature.as_deref().unwrap_or_default(), fixed)
                }
                _ => broken(page, target, fixed, decided_by),
            });
        }
    }
    Ok(Outcome { findings, ..Outcome::default() })
}

/// The target of each link outside code, less its label. Python blanks code first, so a link that code touches has another
/// target there.
fn targets(body: &str) -> Result<Vec<&str>, Reason> {
    if !body.contains("[[") {
        return Ok(Vec::new());
    }
    let masked = shown::without_code(body);
    let mut targets = Vec::new();
    for (start, end) in shown::links_outside_code(body) {
        if masked[start..end] != body.as_bytes()[start..end] {
            return Err(Reason::PageUnported);
        }
        targets.push(read::py_strip(body[start + 2..end - 2].split('|').next().unwrap_or_default()));
    }
    Ok(targets)
}

/// None for a link that names a page or an attachment.
fn fault(corpus: &Corpus, known: &Known, named: &str) -> Result<Option<Fault>, Reason> {
    let below = corpus.below(named).trim_start_matches('/');
    let rooted = named.trim_start_matches('/');
    if known.below.contains(below) || known.full.contains(rooted) {
        return Ok(None);
    }
    let key = read::py_strip(named.strip_suffix(".md").unwrap_or(named)).trim_matches('/');
    let mut moved = Vec::new();
    if named.contains('/') {
        corpus.derived()?;
        if corpus.retired(key)? {
            // Python reads the collection to say whether its row still holds the name.
            return Err(Reason::PageUnported);
        }
        // Python reads a page key by the rules of a link, which take the brackets off.
        if named.contains("[[") || named.contains("]]") {
            return Err(Reason::PageUnported);
        }
        if key.contains('/') {
            moved = corpus.left(key)?;
        }
        if moved.len() == 1 {
            return Ok(None);
        }
    }
    let stems = match key.is_empty() || key.contains('/') {
        true => &[][..],
        false => known.stems.get(key).map_or(&[][..], Vec::as_slice),
    };
    if stems.len() == 1 {
        return Ok(None);
    }
    let titles = match key.is_empty() || !moved.is_empty() || !stems.is_empty() {
        true => &[][..],
        false => known.titled(&fold::title_key(key).ok_or(Reason::NameUnresolved)?)?,
    };
    if titles.len() == 1 {
        return Ok(None);
    }
    let several: Vec<String> = stems.iter().chain(titles).map(|path| (*path).to_owned()).chain(moved).collect();
    let suffix = corpus::split_suffix(corpus::leaf(named)).1;
    let other = !suffix.is_empty() && !suffix.eq_ignore_ascii_case(".md");
    let managed = format!("{}{below}", corpus.prefix());
    if other {
        // `str.lower` can make the ending `.md` only from these letters.
        if corpus.attached(rooted)? || corpus.attached(&managed)? {
            return Ok(None);
        }
        return Ok(Some(Fault::Broken(several)));
    }
    if !several.is_empty() || (suffix.is_empty() && (corpus.collides(rooted)? || corpus.collides(&managed)?)) {
        return Ok(Some(Fault::Broken(several)));
    }
    Ok(Some(Fault::Forward))
}

fn forward(page: &Page, target: &str, version: &str, fixed: bool) -> Finding {
    let mut meta = vec![("signal_version", J::str(version))];
    if fixed {
        meta.push(("immutable", J::Bool(true)));
    }
    Finding {
        category: "forward_reference",
        severity: "info",
        path: page.path.clone(),
        detail: format!("Wikilink [[{target}]] is a forward reference to a page that does not exist yet"),
        proposed_fix: Some(
            "Create the referenced page when ready. If the target is a typo or obsolete, correct or remove the link.".to_owned(),
        ),
        paths: Vec::new(),
        meta: Some(J::obj(meta)),
        decided_by: Vec::new(),
    }
}

fn broken(page: &Page, target: &str, fixed: bool, decided_by: Vec<String>) -> Finding {
    let (note, fix) = match fixed {
        true => (
            " (append-only file — not repairable in place)",
            "Append-only file (Sources/Evidence): the link can't be edited in place. Correct it in the source body desk-side, \
             or accept it as a stray reference in captured material.",
        ),
        false => (
            "",
            "Update the link to the correct target, or remove if obsolete. Common cause: target was renamed or moved without \
             supersession.",
        ),
    };
    Finding {
        category: "broken_wikilink",
        severity: if fixed { "info" } else { "warn" },
        path: page.path.clone(),
        detail: format!("Wikilink [[{target}]] points to a file that doesn't exist{note}"),
        proposed_fix: Some(fix.to_owned()),
        paths: Vec::new(),
        meta: fixed.then(|| J::obj([("immutable", J::Bool(true))])),
        decided_by,
    }
}
