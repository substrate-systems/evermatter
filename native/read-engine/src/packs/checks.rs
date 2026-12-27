//! What an export checks in the text that it would write (`export_checks.py`): a finding that refuses the pack, and one
//! that the owner sees first.
//!
//! A check that finds less than Python's lets a name, a path or an address leave the vault unseen. So a text that this
//! module may read otherwise than Python goes back, and the engine words no limit of its own.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};

use serde::Deserialize;

use super::format::PACK_FILE;
use super::yaml_text::field_path;
use crate::derive::linkify;
use crate::derive::mentions::{identity_key, Index};
use crate::derive::names::{dash_words, prose, trims, unquoted, visible_words};
use crate::derive::text::masked_links;
use crate::derive::unicode::{casefold, is_alnum, is_mark, nfc, nfkc, split_space, strip};
use crate::derive::value::V;
use crate::json::J;
use crate::note::{back, require};
use crate::protocol::Reason::PageUnported;
use crate::save::Refusal;
use crate::sha256::hex_digest;

/// `_MAX_NAME_PREFIXES` and `_MAX_NAME_PAGES`.
const MAX_PREFIXES: usize = 2048;
const MAX_PAGES: usize = 128;
/// The page field that marks a part as sensitive. Its classes are the vault's own.
const SENSITIVITY: &str = "sensitivity";
const BODY: &str = "body";

/// One text that the export writes: its part, its place in the part, and its value.
pub struct Text {
    part: String,
    place: String,
    value: String,
}

impl Text {
    pub fn body(part: &str, value: &str) -> Text {
        Text { part: part.to_owned(), place: BODY.to_owned(), value: value.to_owned() }
    }

    /// `_place`: the field, with the line in a text of several lines.
    fn place(&self, offset: usize) -> String {
        if self.place != BODY && !self.value.trim_matches('\n').contains('\n') {
            return self.place.clone();
        }
        let line = self.value.chars().take(offset).filter(|&c| c == '\n').count() + 1;
        format!("{} line {line}", self.place)
    }
}

#[derive(Clone, Debug, PartialEq)]
pub struct Finding {
    /// Whether it stops the export. The owner can accept any other one.
    pub is_refused: bool,
    kind: &'static str,
    part: String,
    place: String,
    found: String,
    fix: String,
    occurrences: usize,
    /// The title of the page that a name belongs to.
    of: Option<String>,
}

impl Finding {
    pub fn refused(kind: &'static str, part: &str, place: String, found: String, fix: impl Into<String>) -> Finding {
        Finding { is_refused: true, kind, part: part.to_owned(), place, found, fix: fix.into(), occurrences: 1, of: None }
    }

    fn listed(kind: &'static str, part: &str, place: String, found: String, fix: impl Into<String>) -> Finding {
        Finding { is_refused: false, ..Finding::refused(kind, part, place, found, fix) }
    }

    /// The same text gives the same id on every call, so the owner accepts it on the next.
    pub fn id(&self) -> String {
        let digest = hex_digest([self.kind, &self.part, &self.found].join("\0").as_bytes());
        format!("L-{}", &digest[..8])
    }

    pub fn shown(&self) -> J {
        let mut shown = Vec::new();
        if !self.is_refused {
            shown.push(("id", J::Str(self.id())));
        }
        shown.extend([
            ("kind", J::str(self.kind)),
            ("part", J::str(&self.part)),
            ("where", J::str(&self.place)),
            ("found", J::str(&self.found)),
            ("fix", J::str(&self.fix)),
        ]);
        if self.occurrences > 1 {
            shown.push(("occurrences", J::Int(self.occurrences as i64)));
        }
        if let Some(of) = &self.of {
            shown.push(("of", J::str(of)));
        }
        J::obj(shown)
    }
}

/// `frontmatter_texts`: each key and each text of a header, with its place.
pub fn texts_of(part: &str, value: &V, place: &str, texts: &mut Vec<Text>) {
    let mut add = |place: &str, value: &str| {
        texts.push(Text { part: part.to_owned(), place: place.to_owned(), value: value.to_owned() });
    };
    match value {
        V::Str(text) => add(place, text),
        V::Map(entries) => {
            for (key, child) in entries.iter().filter_map(|(key, child)| Some((key.as_str()?, child))) {
                let here = field_path(place, key);
                texts.push(Text { part: part.to_owned(), place: here.clone(), value: key.to_owned() });
                texts_of(part, child, &here, texts);
            }
        }
        V::Seq(items) => {
            for (at, item) in items.iter().enumerate() {
                texts_of(part, item, &format!("{place}[{at}]"), texts);
            }
        }
        _ => {}
    }
}

/// `sensitivity_marks`.
pub fn marks(part: &str, front: &V) -> Result<Option<Finding>, Refusal> {
    let Some(marked) = front.get(SENSITIVITY).filter(|marked| marked.truthy()) else { return Ok(None) };
    let shown = match marked {
        V::Seq(items) => items.iter().map(V::text).collect::<Result<Vec<_>, _>>()?.join(", "),
        one => one.text()?,
    };
    let fix = "Accept it when the pack may carry this part and its sensitivity mark, or leave the part out.";
    Ok(Some(Finding::listed("sensitivity", part, SENSITIVITY.to_owned(), shown, fix)))
}

/// `view_literals`: each value that a saved view filters on.
pub fn literals(part: &str, front: &V) -> Result<Vec<Finding>, Refusal> {
    let mut found = Vec::new();
    if let Some(views) = front.get("views") {
        literals_below(views, "views", &mut found)?;
    }
    let fix = "Accept it when the pack may carry this value, or replace it with one that any user could use.";
    let finding = |(place, literal)| Finding::listed("view_literal", part, place, literal, fix);
    Ok(found.into_iter().map(finding).collect())
}

/// `_literals`.
fn literals_below(node: &V, place: &str, found: &mut Vec<(String, String)>) -> Result<(), Refusal> {
    match node {
        V::Map(entries) => {
            if let Some(value) = node.get("value").filter(|_| node.has("op") || node.has("column")) {
                scalars(value, &format!("{place}.value"), found)?;
            }
            for (key, child) in entries.iter().filter_map(|(key, child)| Some((key.as_str()?, child))) {
                match (key, child) {
                    ("filters", V::Map(columns)) => {
                        for (column, literal) in columns {
                            scalars(literal, &format!("{place}.filters.{}", column.text()?), found)?;
                        }
                    }
                    ("date_from" | "date_to", _) => scalars(child, &format!("{place}.{key}"), found)?,
                    _ => literals_below(child, &format!("{place}.{key}"), found)?,
                }
            }
        }
        V::Seq(items) => {
            for (at, item) in items.iter().enumerate() {
                literals_below(item, &format!("{place}[{at}]"), found)?;
            }
        }
        _ => {}
    }
    Ok(())
}

/// `_scalars`.
fn scalars(value: &V, place: &str, found: &mut Vec<(String, String)>) -> Result<(), Refusal> {
    match value {
        V::Seq(items) => {
            for (at, item) in items.iter().enumerate() {
                scalars(item, &format!("{place}[{at}]"), found)?;
            }
        }
        V::Null | V::Map(_) => {}
        literal => found.push((place.to_owned(), literal.text()?)),
    }
    Ok(())
}

/// What the door states of the names of the vault (`export_checks.name_check`, `save_state_packs`).
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Stated {
    owner: Owner,
    /// None where no checkpoint of the vault is current, so that Python looks up no name at all.
    index: Option<Published>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Owner {
    /// `owner_identity.OwnerPage.state`, and whether it names one page.
    state: String,
    is_identified: bool,
    path: Option<String>,
    names: Vec<String>,
}

/// The published index of names, as far as it can answer an export.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Published {
    /// Whether nothing but the texts could leave the check unfinished.
    is_complete: bool,
    /// Whether the graph could be read, which has the names of a page.
    is_graph_read: bool,
    /// The Entity pages that a first word leads to, by their place in `pages`.
    words: HashMap<String, Vec<usize>>,
    /// The first words that lead to more pages than Python reads.
    crowded: HashSet<String>,
    /// Each Entity page with its names, or none for a page that the check takes no name from.
    pages: Vec<(String, Option<Vec<String>>)>,
}

/// Names to look for (`name_mentions.NameIndex`).
struct Names {
    index: Index,
    /// Each name of two words or more that one page alone has, as `_squash` leaves it, with that page.
    joined: Vec<(Vec<char>, String)>,
    is_empty: bool,
}

impl Names {
    fn of(pages: &[(String, Vec<String>)]) -> Names {
        let mut keys: Vec<(String, Vec<&str>)> = Vec::new();
        let mut places: HashMap<String, usize> = HashMap::new();
        for (path, names) in pages {
            for key in names.iter().map(|name| identity_key(name)).filter(|key| !key.is_empty()) {
                let at = *places.entry(key.clone()).or_insert_with(|| {
                    keys.push((key, Vec::new()));
                    keys.len() - 1
                });
                if keys[at].1.last() != Some(&path.as_str()) {
                    keys[at].1.push(path);
                }
            }
        }
        let is_empty = keys.is_empty();
        let joined = keys.into_iter().filter(|(key, owners)| owners.len() == 1 && split_space(key).nth(1).is_some());
        let joined = joined.map(|(key, owners)| (squash(&key.chars().collect::<Vec<_>>()).0, owners[0].to_owned()));
        let joined = joined.filter(|(name, _)| !name.is_empty()).collect();
        let index = Index::new(&pages.iter().cloned().collect::<BTreeMap<_, _>>());
        Names { index, joined, is_empty }
    }

    /// `_name_matches`: each name once at each place, whichever spelling finds it.
    fn matches(&self, value: &str, is_owner: bool) -> Result<Vec<Mention>, Refusal> {
        if self.is_empty {
            return Ok(Vec::new());
        }
        let (mut seen, mut found) = (HashSet::new(), Vec::new());
        for variant in variants(value)? {
            let text: Vec<char> = variant.chars().collect();
            for mention in self.spaced(&text, is_owner)?.into_iter().chain(self.run_together(&text)) {
                if seen.insert((mention.path.clone(), mention.start)) {
                    found.push(mention);
                }
            }
        }
        Ok(found)
    }

    /// `_spaced`: the names in the text, and in the text read as words.
    fn spaced(&self, text: &[char], is_owner: bool) -> Result<Vec<Mention>, Refusal> {
        let mut found = BTreeMap::new();
        for read in [text.to_vec(), as_words(text)] {
            for (path, (start, end)) in self.mentions(&read, is_owner)? {
                let written = text[start..end].iter().collect();
                found.entry(start).or_insert(Mention { path, start, written });
            }
        }
        Ok(found.into_values().collect())
    }

    /// `find_mentions` for the owner's name, which counts wherever it stands, and `_mentions` for any other.
    fn mentions(&self, text: &[char], is_owner: bool) -> Result<Vec<(String, (usize, usize))>, Refusal> {
        let find = |mask: &[(usize, usize)]| -> Vec<_> {
            self.index.find(text, mask).into_iter().map(|found| (found.path.to_owned(), found.span)).collect()
        };
        let anywhere = find(&[]);
        if is_owner || anywhere.is_empty() {
            return Ok(anywhere);
        }
        // Python reads the whole text where the Markdown has no place for a region.
        Ok(prose(text, &masked_links(text), &[])?.map_or(anywhere, |prose| find(&prose.mask)))
    }

    /// `_run_together`: the names whose words nothing separates.
    fn run_together(&self, text: &[char]) -> Vec<Mention> {
        let (squashed, places) = squash(text);
        let mut found = Vec::new();
        for (name, path) in &self.joined {
            let mut at = 0;
            while at + name.len() <= squashed.len() {
                if !squashed[at..].starts_with(name) {
                    at += 1;
                    continue;
                }
                let (start, end) = (places[at], places[at + name.len() - 1] + 1);
                found.push(Mention { path: path.clone(), start, written: text[start..end].iter().collect() });
                at += name.len();
            }
        }
        found
    }
}

struct Mention {
    path: String,
    start: usize,
    written: String,
}

/// `_variants`: the text, and the text as a reader of the page sees it. The engine has no table of the named characters
/// of HTML, so a text that may hold one goes back.
fn variants(value: &str) -> Result<Vec<String>, Refusal> {
    let decoded = unquoted(value);
    let mut after = decoded.split('&').skip(1);
    require(!after.any(|rest| rest.starts_with(|c: char| c == '#' || c.is_ascii_alphabetic())), PageUnported)?;
    let seen = nfc(&decoded);
    Ok(if seen == value { vec![seen] } else { vec![value.to_owned(), seen] })
}

/// `_as_words`.
fn as_words(text: &[char]) -> Vec<char> {
    text.iter().map(|&c| if is_alnum(c) { c } else { ' ' }).collect()
}

/// `_squash`: the letters and the digits without case and accents, and where each one stood.
fn squash(text: &[char]) -> (Vec<char>, Vec<usize>) {
    use unicode_normalization::UnicodeNormalization;

    let (mut kept, mut places) = (Vec::new(), Vec::new());
    for (at, &character) in text.iter().enumerate() {
        // A mark is no letter and no digit, so the test of its class adds nothing.
        for part in std::iter::once(character).nfkd().filter(|&part| is_alnum(part) && !is_mark(part)) {
            for folded in casefold(part.encode_utf8(&mut [0; 4])).chars() {
                kept.push(folded);
                places.push(at);
            }
        }
    }
    (kept, places)
}

/// `working_set_index.normalize`.
fn normalized(word: &str) -> String {
    casefold(strip(&nfkc(word))).replace('\u{2019}', "'").replace('\u{2010}', "-").replace('\u{ad}', "")
}

/// `_name_prefixes` of one text, in its order, until `take` has enough.
fn prefixes(value: &str, take: &mut dyn FnMut(&str) -> bool) -> Result<bool, Refusal> {
    for variant in variants(value)? {
        let text: Vec<char> = variant.chars().collect();
        let spaced = as_words(&text);
        let spellings = if spaced == text { vec![text] } else { vec![text, spaced] };
        for text in &spellings {
            let words = visible_words(text, &[]);
            let separated = dash_words(text, &words);
            let mut seen = HashSet::new();
            for &(start, end) in words.iter().chain(&separated) {
                let word = &text[start..end];
                if !seen.insert(word) {
                    continue;
                }
                let trails = trims(word.iter().rev());
                for lead in trims(word.iter()) {
                    for trail in trails.iter().filter(|&&trail| lead + trail < word.len()) {
                        let shown: String = word[lead..word.len() - trail].iter().collect();
                        let name = normalized(&shown);
                        let Some(first) = split_space(&name).next() else { continue };
                        for (at, last) in first.char_indices() {
                            if !take(&first[..at + last.len_utf8()]) {
                                return Ok(false);
                            }
                        }
                    }
                }
            }
        }
    }
    Ok(true)
}

/// What `name_check` found: whom to look for, and whether the check could finish.
pub struct NameCheck {
    owner: Names,
    others: Option<Names>,
    owner_path: Option<String>,
    is_complete: bool,
    /// The state of an owner whose page Python cannot name.
    unknown_owner: Option<String>,
}

impl NameCheck {
    pub fn new(stated: Stated, texts: &[Text]) -> Result<NameCheck, Refusal> {
        let Stated { owner, index } = stated;
        require(owner.is_identified == owner.path.is_some(), PageUnported)?;
        let (others, is_complete) = match index {
            None => (None, false),
            Some(index) => index.names(texts)?,
        };
        let names = owner.path.iter().map(|path| (path.clone(), owner.names.clone())).collect::<Vec<_>>();
        Ok(NameCheck {
            owner: Names::of(&names),
            others,
            owner_path: owner.path,
            is_complete,
            unknown_owner: (!owner.is_identified).then_some(owner.state),
        })
    }

    /// `owner_unchecked`.
    pub fn unchecked(&self) -> Option<Finding> {
        let Some(state) = &self.unknown_owner else {
            let fix = "The indexed name check could not finish. Read every exported text for other people's names before accepting.";
            let finding = || Finding::listed("names_unchecked", PACK_FILE, "name index".into(), "incomplete".into(), fix);
            return (!self.is_complete).then(finding);
        };
        let indexed = if self.is_complete { "" } else { " The indexed name check was also incomplete." };
        let fix = format!(
            "The owner page is {state}, so the owner's name was not checked.{indexed} Read every exported text for names \
             before accepting."
        );
        Some(Finding::listed("owner_unchecked", PACK_FILE, "owner page".into(), state.clone(), fix))
    }
}

impl Published {
    /// `_indexed_names`.
    fn names(self, texts: &[Text]) -> Result<(Option<Names>, bool), Refusal> {
        let (mut words, mut is_whole) = (HashSet::new(), true);
        for text in texts {
            is_whole = prefixes(&text.value, &mut |prefix| {
                if words.contains(prefix) {
                    return true;
                }
                words.len() < MAX_PREFIXES && words.insert(prefix.to_owned())
            })?;
            if !is_whole {
                break;
            }
        }
        let is_crowded = words.iter().any(|word| self.crowded.contains(word));
        let found: BTreeSet<usize> = words.iter().filter_map(|word| self.words.get(word)).flatten().copied().collect();
        let page = |at| self.pages.get(at).map(|(path, names)| (path, at, names));
        let mut pages = found.into_iter().map(page).collect::<Option<Vec<_>>>().ok_or_else(|| back(PageUnported))?;
        pages.sort();
        let is_complete = self.is_complete && is_whole && !is_crowded && pages.len() <= MAX_PAGES;
        if !pages.is_empty() && !self.is_graph_read {
            return Ok((None, false));
        }
        pages.truncate(MAX_PAGES);
        // The graph gives the pages in an order of its own, in which the check then looks for their names.
        pages.sort_by_key(|(_, at, _)| *at);
        let named: Vec<_> = pages.into_iter().filter_map(|(path, _, names)| Some((path.clone(), names.clone()?))).collect();
        Ok((Some(Names::of(&named)), is_complete))
    }
}

/// The spellings of a place in the vault: `kbdir.managed_join("")`, and the root as written and as resolved, in order.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Roots {
    pub managed: String,
    pub roots: BTreeSet<String>,
}

/// `check_texts`: the paths, the addresses and the names of every text, each once for its kind, part and value.
pub fn check(roots: &Roots, texts: &[Text], names: &NameCheck) -> Result<Vec<Finding>, Refusal> {
    let mut found: Vec<Finding> = Vec::new();
    let mut places: HashMap<(&'static str, String, String), usize> = HashMap::new();
    let mut add = |finding: Finding| {
        let key = (finding.kind, finding.part.clone(), finding.found.clone());
        match places.get(&key) {
            Some(&at) => found[at].occurrences += 1,
            None => {
                places.insert(key, found.len());
                found.push(finding);
            }
        }
    };
    for text in texts {
        let (part, value) = (text.part.as_str(), text.value.as_str());
        let letters: Vec<char> = value.chars().collect();
        for (offset, path) in paths(roots, value, &letters) {
            let fix = "Remove the path, or name the place without its location in the vault.";
            add(Finding::refused("vault_path", part, text.place(offset), path, fix));
        }
        for (start, end) in linkify::links(&letters) {
            let url = address(&letters[start..end])?;
            let fix = "Accept it when the pack may carry this address, or remove it.";
            add(Finding::listed("url", part, text.place(start), url, fix));
        }
        for mention in names.owner.matches(value, true)? {
            let fix = "Replace the owner's name with a neutral example, or remove it.";
            let of = Some(title(&mention.path)?);
            add(Finding { of, ..Finding::refused("owner_name", part, text.place(mention.start), mention.written, fix) });
        }
        let others = names.others.as_ref().map_or(Ok(Vec::new()), |others| others.matches(value, false))?;
        for mention in others.into_iter().filter(|mention| Some(&mention.path) != names.owner_path.as_ref()) {
            let fix = "Accept it when the pack may carry this person or organisation, or replace it with a neutral example.";
            let of = Some(title(&mention.path)?);
            add(Finding { of, ..Finding::listed("name", part, text.place(mention.start), mention.written, fix) });
        }
    }
    Ok(found)
}

/// `Path(path).stem` of a page.
fn title(path: &str) -> Result<String, Refusal> {
    let name = path.rsplit('/').next().unwrap_or_default();
    let title = name.strip_suffix(".md").filter(|title| !title.is_empty());
    title.map(str::to_owned).ok_or_else(|| back(PageUnported))
}

/// `_paths`: the first of each kind of vault path, with its offset in characters.
fn paths(roots: &Roots, value: &str, letters: &[char]) -> Vec<(usize, String)> {
    let mut found = Vec::new();
    let find = |text: &str, part: &str| text.find(part).map(|at| text[..at].chars().count());
    if !roots.managed.is_empty() {
        // Python counts in the folded text too, which can be longer.
        found.extend(find(&casefold(value), &casefold(&roots.managed)).map(|at| (at, roots.managed.clone())));
    }
    found.extend(roots.roots.iter().filter_map(|root| Some((find(value, root)?, root.clone()))));
    let is_drive = |at: usize| {
        letters[at].is_ascii_alphabetic()
            && letters[at + 1] == ':'
            && matches!(letters[at + 2], '\\' | '/')
            && !(at > 0 && letters[at - 1].is_ascii_alphanumeric())
    };
    let drive = (0..letters.len().saturating_sub(2)).find(|&at| is_drive(at));
    found.extend(drive.map(|at| (at, letters[at..at + 3].iter().collect())));
    found
}

/// The address of a link as linkify-it completes it: a bare host gets a scheme, and so does a bare email. An email's
/// name cannot hold a slash, and a host is followed by nothing but its path.
fn address(link: &[char]) -> Result<String, Refusal> {
    let written: String = link.iter().collect();
    let begins = |scheme: &str| written.get(..scheme.len()).is_some_and(|head| head.eq_ignore_ascii_case(scheme));
    if ["http://", "https://", "ftp://", "//"].iter().any(|scheme| begins(scheme)) {
        return Ok(written);
    }
    if begins("mailto:") {
        // A name that no address with a scheme can begin with is the name of a bare one.
        require(!written["mailto:".len()..].starts_with(['@', '"']), PageUnported)?;
        return Ok(written);
    }
    let host = &written[..written.find(['/', '?', '#']).unwrap_or(written.len())];
    Ok(format!("{}{written}", if host.contains('@') { "mailto:" } else { "http://" }))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn stated(names: &[(&str, &[&str])]) -> Names {
        let own = |names: &[&str]| names.iter().map(|&name| name.to_owned()).collect();
        Names::of(&names.iter().map(|(path, names)| ((*path).to_owned(), own(names))).collect::<Vec<_>>())
    }

    #[test]
    fn a_name_is_found_however_its_words_are_joined() {
        let names = stated(&[("E/Plane Maker.md", &["Plane Maker"]), ("E/Größe Eins.md", &["Größe Eins"])]);
        for text in ["Plane Maker", "plane-maker", "PlaneMaker", "a/plane.maker/b", "Plane%20Maker", "PLANE\nMAKER"] {
            assert_eq!(names.matches(text, false).unwrap().len(), 1, "{text}");
        }
        assert_eq!(names.matches("GRÖSSE_EINS", true).unwrap()[0].written, "GRÖSSE_EINS");
        assert!(names.matches("Plane and Maker", true).unwrap().is_empty());
        assert!(names.matches("AT&amp;T", true).is_err(), "a named character");
    }

    #[test]
    fn a_name_of_two_pages_is_nobodys() {
        let names = stated(&[("E/a.md", &["Plane Maker"]), ("E/b.md", &["plane maker"])]);
        assert!(names.matches("Plane Maker and PlaneMaker", true).unwrap().is_empty());
    }

    #[test]
    fn a_drive_and_a_root_are_paths_and_a_scheme_is_none() {
        let roots = Roots { managed: "Kit Base/".into(), roots: ["/srv/kit".to_owned()].into() };
        let found = |text: &str| paths(&roots, text, &text.chars().collect::<Vec<_>>());
        assert_eq!(found("see kit base/a, /srv/kit/b and C:\\example\\x or D:/example/y").len(), 3);
        assert_eq!(found("ab C:/example/x"), [(3, "C:/".to_owned())]);
        assert!(found("http://a.org xC:/y C:y /srv/Kit").is_empty());
    }
}

/// The proof that `native/test_pack_export.py` runs on what Python itself makes of each character.
#[cfg(test)]
mod proof {
    use std::path::PathBuf;

    use super::*;
    use crate::derive::pyjson::{dumps, UNICODE_COMPACT};

    #[test]
    #[ignore = "native/test_pack_export.py gives the texts and runs it"]
    fn read_the_texts() {
        let folder = PathBuf::from(std::env::var_os("EVERMATTER_EXPORT_CALLS").expect("the folder of the texts"));
        let texts: Vec<String> =
            serde_json::from_slice(&std::fs::read(folder.join("texts.json")).expect("the texts")).expect("a list of texts");
        let read = |text: &String| {
            let letters: Vec<char> = text.chars().collect();
            let (kept, places) = squash(&letters);
            let list = |texts: Vec<String>| J::Arr(texts.into_iter().map(J::Str).collect());
            let mut firsts = Vec::new();
            let take = &mut |first: &str| {
                firsts.push(first.to_owned());
                true
            };
            let seen = variants(text).ok().zip(prefixes(text, take).ok()).map(|(seen, _)| seen);
            J::Arr(vec![
                J::Str(as_words(&letters).into_iter().collect()),
                J::Str(kept.into_iter().collect()),
                J::Arr(places.into_iter().map(|place| J::Int(place as i64)).collect()),
                J::Str(normalized(text)),
                seen.map_or(J::Null, |seen| J::Arr(vec![list(seen), list(firsts)])),
            ])
        };
        let made = J::Arr(texts.iter().map(read).collect());
        std::fs::write(folder.join("read.json"), dumps(&made, UNICODE_COMPACT)).expect("the answers are written");
    }
}
