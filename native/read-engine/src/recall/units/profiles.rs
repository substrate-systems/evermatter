//! The profiles of the domains that the turn touches (`domain_profiles.read` and `compile_block`, and
//! `domain_profile_selection.select`).

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::sync::LazyLock;

use regex::Regex;
use serde::Deserialize;
use serde_json::{Number, Value};

use crate::derive::unicode::{casefold, is_alnum};
use crate::json::J;
use crate::protocol::{Reason, Record};
use crate::recall::asked::{Asked, Token};
use crate::recall::catalogue::Placement;
use crate::recall::handed::{HeldProfiles, Touched};
use crate::recall::map::length;
use crate::recall::parts::{rules, Draft, Entry, Part};
use crate::recall::reach::Reach;
use crate::recall::Recall;
use crate::search::ties::NEAR;

use super::session::{self, collapsed, digest, item, Line, Served, Session};

pub const PART: Entry = Entry::ported("domain_profiles", &["turn_slice"], admit);

/// `domain_profiles.DEFINITIONS_FRAME`: it frames the definitions, which stand on one line.
const FRAME: &str = "- profile definitions: ";
/// `domain_profiles.DEFINITIONS_SEPARATOR`.
const SEPARATOR: &str = "; ";
/// `domain_profiles.SESSION_LINE_MIN_CHARS`.
const LEAST: i64 = 160;
/// `domain_profiles.SHORTENED_MARK`.
const MARK: &str = " \u{2026}";
/// The pattern of `domain_profiles._CLOSING_PART`.
static CLOSING: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"(?:\s+(?:#[^\s#]+|\([^()]*(?:\([^()]*\)[^()]*)*\)))+$").expect("a fixed expression"));

/// `read_engine_recall_units._domain_profiles`.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Profiles {
    enabled: bool,
    about: String,
    /// What the block says when a line is cut, and when it only names a profile.
    note_cut: String,
    note_omitted: String,
    /// What it says when a later change may not show (`session_units.UNCHECKED_LINES`).
    unchecked: String,
    /// What stands before the names of the profiles that were not sent, and the entry of the token that says they were.
    others: String,
    names_held: String,
    /// The characters that those names take at most, and what counts the rest; the same for the entries of `omitted`.
    others_most: usize,
    others_more: String,
    omitted_most: usize,
    note_unlisted: String,
    semantic_floor: Number,
    /// How far the best page must lie above the middle one, where at least `least_pages` have a score.
    semantic_margin: Option<Number>,
    least_pages: usize,
    lexical_floor: Number,
    /// How many domains the turn selects, if the vault limits them, and how many the subjects add.
    most_domains: Option<usize>,
    most_subjects: usize,
    /// The characters of one profile and of all of them.
    each: i64,
    total: i64,
    domains: HashMap<String, Domain>,
    /// The projects of clients, whose profiles are served only where the request is about them.
    scoped: HashSet<String>,
    subjects: Vec<Subject>,
    /// What each category of the vocabulary means.
    meanings: HashMap<String, String>,
    /// The categories whose meaning names a skill or holds for some pages only.
    by_page: HashSet<String>,
    /// The categories that every vault shares.
    shared: HashSet<String>,
    session: session::Rules,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Domain {
    label: String,
    /// The domains above it, the nearest first.
    above: Vec<String>,
    /// The projects that hold it, where all of them are clients' (`client_domains`).
    clients: Vec<String>,
}

/// A project that the request works on.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Subject {
    project: String,
    label: String,
    how: String,
    domains: Vec<String>,
}

/// The page that is the profile of a domain, or one of them.
struct Page {
    path: String,
    reference: String,
    domain: String,
}

/// What selects a page, in the order in which the selected ones stand.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
enum Route {
    Named,
    Meaning,
    Words,
}

/// The reading that scored a page (`PageReading`).
struct Chosen {
    route: Route,
    score: f64,
    strength: f64,
}

/// What the turn and the subjects touch (`Reading`). Each list holds a domain once.
struct Reading<'r> {
    selected: Vec<(&'r str, Chosen)>,
    subjects: Vec<&'r str>,
    cut_subjects: Vec<&'r str>,
    cut_selected: Vec<&'r str>,
    touched: Vec<&'r str>,
}

/// The pages that a turn may be about, the strongest first.
type Selected<'p> = Vec<(&'p Page, Chosen)>;

/// A place in the block's list of profiles.
enum Slot<'r> {
    Held(J),
    Owed(&'r str, Profile<'r>),
}

/// The profile of one domain, before the block's own bound.
struct Profile<'r> {
    label: &'r str,
    served: Served,
    generation: String,
}

/// The reference of a line, or of its page, with the meaning of one of its categories.
type Meant<'m> = (&'m str, &'m str, &'m str);

fn admit(_: &Asked, sent: Option<&Value>) -> Result<Box<dyn Part>, Reason> {
    Ok(Box::new(rules::<Profiles>(sent)?))
}

impl Part for Profiles {
    fn attach(&self, recall: &Recall, draft: &mut Draft) -> Result<(), Reason> {
        if !self.enabled {
            draft.hold(Touched(Vec::new()));
            draft.hold(HeldProfiles(Vec::new()));
            return Ok(());
        }
        let pages = self.pages(recall)?;
        let mut by_domain: BTreeMap<&str, Vec<&Page>> = BTreeMap::new();
        for page in &pages {
            by_domain.entry(&page.domain).or_default().push(page);
        }
        let (selection, evidence) = self.select(recall, &pages)?;
        let reading = self.read(selection, &by_domain);
        let reached = self.with_above(&reading.touched)?;
        let inherited: Vec<&str> = reached.iter().copied().filter(|domain| by_domain.contains_key(domain)).collect();
        let mut order = Vec::new();
        if reading.touched.len() > 1 {
            // What the turn named fits before what stands above it.
            add(&mut order, reading.touched.iter().copied().filter(|domain| by_domain.contains_key(domain)));
        }
        add(&mut order, inherited.iter().copied());
        let mut cut = Vec::new();
        let dropped = reading.cut_selected.iter().chain(&reading.cut_subjects).copied();
        add(&mut cut, dropped.filter(|domain| by_domain.contains_key(domain) && !inherited.contains(domain)));
        let known = &recall.asked.token.profiles;
        let naming = !recall.asked.turn.trim().is_empty() && Token::of(known, &self.names_held).is_none();
        let mut rest: Vec<&str> = by_domain.keys().copied().filter(|_| naming).collect();
        rest.retain(|domain| !order.contains(domain) && !cut.contains(domain) && Token::of(known, domain).is_none());

        let domains: BTreeMap<&String, &str> = order
            .iter()
            .chain(&cut)
            .chain(&rest)
            .flat_map(|domain| by_domain[domain].iter().map(|page| (&page.path, *domain)))
            .collect();
        let session = Session::new(recall, &self.session)?;
        let admitted = session.admit_standing(domains.keys().copied(), |page| {
            Ok(self.session.profile(page)?
                && place(&page.declared("topics")?, &recall.frame.placement)?.as_deref() == domains.get(&page.path).copied())
        })?;
        let unproven = admitted.unproven;
        let mut lines: HashMap<&str, Vec<Line>> = HashMap::new();
        for line in admitted.lines {
            let domain = *domains.get(&line.path).ok_or(Reason::StoreError)?;
            lines.entry(domain).or_default().push(line);
        }

        let (mut profiles, mut omitted) = (Vec::new(), Vec::new());
        let mut held = Vec::new();
        let mut slots: Vec<Slot> = Vec::new();
        let record = |page: &Page| -> Result<Record, Reason> {
            Ok(Record {
                path: page.path.clone(),
                unit: page.reference.clone(),
                revision: recall.pages.revision(&page.path)?,
                fragment: format!("[{}]", page.reference),
                whole: false,
            })
        };
        let unfit = |domain: &str, label: &str, draft: &mut Draft| -> Result<J, Reason> {
            let page = by_domain[domain][0];
            draft.records.push(record(page)?);
            let named = [("domain", J::str(domain)), ("label", J::str(label)), ("ref", J::str(&page.reference))];
            self.entry(named, domain, &reading)
        };
        for domain in order {
            let Some(mut profile) = self.profile(domain, lines.remove(domain), session.today)? else { continue };
            if profile.served.lines.is_empty() {
                omitted.push(unfit(domain, profile.label, draft)?);
                continue;
            }
            // The meaning of a category can change while its page does not.
            let offered = J::Arr(self.meant(&profile.served)?.into_iter().map(|(reference, category, meaning)| {
                J::Arr(vec![J::str(reference), J::obj([("category", J::str(category)), ("definition", J::str(meaning))])])
            }).collect());
            profile.generation = digest(&J::Arr(vec![J::Str(profile.generation), offered]))?;
            if Token::of(&recall.asked.token.profiles, domain) == Some(&profile.generation) {
                // The caller holds these lines, so they take no room and need no definition.
                held.push((domain.to_owned(), profile.generation.clone()));
                let unchanged = profile.entry(domain, profile.generation.clone()).map(|(name, value)| match name {
                    "state" => (name, J::str("unchanged")),
                    "lines" => (name, J::Arr(Vec::new())),
                    _ => (name, value),
                });
                slots.push(Slot::Held(self.entry(unchanged, domain, &reading)?));
                continue;
            }
            slots.push(Slot::Owed(domain, profile));
        }
        let owed: Vec<&Profile> =
            slots.iter().filter_map(|slot| if let Slot::Owed(_, profile) = slot { Some(profile) } else { None }).collect();
        let mut fitted = self.within(&owed).into_iter();
        let (mut shown, mut whole, mut used): (Vec<Profile>, bool, i64) = (Vec::new(), true, 0);
        for slot in slots {
            let (domain, profile) = match slot {
                Slot::Held(entry) => {
                    profiles.push(entry);
                    continue;
                }
                Slot::Owed(domain, profile) => (domain, profile),
            };
            let kept = fitted.next().ok_or(Reason::StoreError)?;
            if kept.is_empty() {
                omitted.push(unfit(domain, profile.label, draft)?);
                continue;
            }
            whole &= kept.len() == profile.served.lines.len() && kept.iter().all(Option::is_none);
            let mut lines = Vec::new();
            for ((line, due), cut) in profile.served.lines.iter().zip(&kept) {
                let due = due.as_deref();
                draft.records.push(Record {
                    path: line.path.clone(),
                    unit: line.reference.clone(),
                    revision: line.revision,
                    fragment: written(profile.label, line, due),
                    whole: false,
                });
                let text = cut.as_deref().unwrap_or(&line.text);
                used += printed(profile.label, line, text, due) + 1;
                let mut written = line.clone();
                written.text = text.to_owned();
                let mut written = item(&written, due);
                if let (J::Obj(fields), Some(_)) = (&mut written, cut) {
                    fields.push(("shortened".to_owned(), J::Bool(true)));
                }
                lines.push(written);
            }
            let left_out = (profile.served.lines.len() - kept.len()) as i64;
            held.push((domain.to_owned(), profile.generation.clone()));
            let entry = profile.entry(domain, profile.generation.clone()).map(|(name, value)| match (name, value) {
                ("lines", _) => (name, J::Arr(std::mem::take(&mut lines))),
                ("omitted", J::Int(count)) => (name, J::Int(count + left_out)),
                (_, value) => (name, value),
            });
            profiles.push(self.entry(entry, domain, &reading)?);
            shown.push(profile);
        }
        for domain in &cut {
            if let Some(profile) = self.profile(domain, lines.remove(domain), session.today)? {
                omitted.push(unfit(domain, profile.label, draft)?);
            }
        }
        let mut others = Vec::new();
        for domain in &rest {
            if let Some(profile) = self.profile(domain, lines.remove(domain), session.today)? {
                draft.records.push(record(by_domain[domain][0])?);
                others.push(profile.label);
            }
        }
        others.sort_unstable();
        let unlisted = omitted.len().saturating_sub(self.omitted_most);
        omitted.truncate(self.omitted_most);
        let counted = counted(&self.note_unlisted, unlisted);
        let notes: Vec<&str> =
            [(!whole, &self.note_cut), (!omitted.is_empty(), &self.note_omitted), (unlisted > 0, &counted)]
                .into_iter()
                .filter_map(|(said, note)| said.then_some(note.as_str()))
                .collect();
        let state = if profiles.is_empty() && omitted.is_empty() { "empty" } else { "ready" };
        let mut block = vec![
            ("state", J::str(state)),
            ("profiles", J::Arr(profiles)),
            ("omitted", J::Arr(omitted)),
            ("selection", J::str(evidence)),
        ];
        if !others.is_empty() {
            block.push(("others", J::Str(self.named(&others))));
            held.insert(0, (self.names_held.clone(), "named".to_owned()));
        } else if let Some(named) = Token::of(known, &self.names_held) {
            // It comes once, so no number of served profiles may push it out.
            held.insert(0, (self.names_held.clone(), named.clone()));
        }
        if let Some((definitions, left_out)) = self.define(&shown, self.total - used)? {
            block.extend([("category_definitions", J::Arr(definitions)), ("definitions_omitted", J::Int(left_out))]);
        }
        if !shown.is_empty() {
            block.push(("about", J::str(&self.about)));
            if unproven {
                block.push(("unchecked", J::str(&self.unchecked)));
            }
        }
        if !notes.is_empty() {
            block.push(("note", J::Str(notes.join(" "))));
        }
        let reached = reached.into_iter().map(str::to_owned).collect();
        draft.put("domain_profiles", J::obj(block))?;
        draft.hold(HeldProfiles(held));
        draft.hold(Touched(reached));
        Ok(())
    }
}

/// A sentence of Python with its count.
fn counted(sentence: &str, count: usize) -> String {
    sentence.replace("{count}", &count.to_string())
}

impl Profiles {
    /// `domain_profiles._named`.
    fn named(&self, names: &[&str]) -> String {
        let mut room = self.others_most;
        let fits = |name: &&&str| match room.checked_sub(name.chars().count() + 2) {
            Some(left) => {
                room = left;
                true
            }
            None => false,
        };
        let shown = names.iter().take_while(fits).count();
        let more = if shown < names.len() { counted(&self.others_more, names.len() - shown) } else { String::new() };
        format!("{}{}{more}", self.others, names[..shown].join(", "))
    }

    /// `profile_pages`: the pages that the catalogue marks as profiles and that name one domain, by path.
    fn pages(&self, recall: &Recall) -> Result<Vec<Page>, Reason> {
        let lost = |_: rusqlite::Error| Reason::StoreError;
        let mut statement = recall
            .catalogue
            .prepare_cached("SELECT entry_id, path, ref FROM entries WHERE profile = 1 AND path != '' ORDER BY path")
            .map_err(lost)?;
        let mut topics = recall
            .catalogue
            .prepare_cached("SELECT raw FROM declared_topics_raw WHERE entry_id = ?")
            .map_err(lost)?;
        let mut projects = recall
            .catalogue
            .prepare_cached("SELECT project_key FROM entry_projects WHERE entry_id = ?")
            .map_err(lost)?;
        let said = format!(" {} ", spoken(&recall.asked.turn));
        let mut rows = statement.query([]).map_err(lost)?;
        let mut pages: Vec<Page> = Vec::new();
        while let Some(row) = rows.next().map_err(lost)? {
            let entry: String = row.get(0).map_err(lost)?;
            let declared: Vec<String> = topics
                .query_map([&entry], |row| row.get(0))
                .and_then(|rows| rows.collect())
                .map_err(lost)?;
            let Some(domain) = place(&declared, &recall.frame.placement)? else { continue };
            // `_fitting_here`: the profile of a client that this request is not about.
            let mut of: Vec<String> =
                projects.query_map([&entry], |row| row.get(0)).and_then(|rows| rows.collect()).map_err(lost)?;
            of.extend_from_slice(&self.domain(&domain)?.clients);
            if of.iter().any(|project| self.scoped.contains(project))
                && !self.subjects.iter().any(|subject| of.contains(&subject.project))
                && !self.names(&domain)?.iter().any(|name| said.contains(&format!(" {} ", spoken(name))))
            {
                continue;
            }
            let path: String = row.get(1).map_err(lost)?;
            let reference: Option<String> = row.get(2).map_err(lost)?;
            let reference = reference.filter(|reference| !reference.is_empty()).unwrap_or_else(|| path.clone());
            pages.push(Page { path, reference, domain });
        }
        Ok(pages)
    }

    /// The names of the profile of a domain.
    fn names<'n>(&'n self, domain: &'n str) -> Result<[&'n str; 2], Reason> {
        Ok([domain, &self.domain(domain)?.label])
    }

    /// `select`: the pages that the turn names or that the one reading that scored them selects, and the evidence that
    /// was read.
    fn select<'p>(&self, recall: &Recall, pages: &'p [Page]) -> Result<(Selected<'p>, &'static str), Reason> {
        if pages.is_empty() || recall.asked.turn.is_empty() {
            return Ok((Vec::new(), "none"));
        }
        let floor = |floor: &Number| floor.as_f64().ok_or(Reason::BadFrame);
        let (semantic, lexical) = (floor(&self.semantic_floor)?, floor(&self.lexical_floor)?);
        let near = f64::from(NEAR);
        let mut by_meaning: HashMap<&str, f64> = HashMap::new();
        // The worker selects with the vector that an earlier part made, and makes none for this one.
        if let Some(meaning) = recall.meaning.as_ref().filter(|meaning| meaning.encoded()) {
            let withheld = meaning.withheld(recall.reader)?;
            for page in pages.iter().filter(|page| !withheld.contains(&page.path)) {
                let Some(score) = meaning.best(&page.path, recall.reader.control)? else { continue };
                let score = f64::from(score);
                let from_half = ((score * 1000.0).rem_euclid(1.0) - 0.5).abs() / 1000.0;
                if (score - semantic).abs() <= near || from_half <= near {
                    return Err(Reason::VectorLane);
                }
                by_meaning.insert(&page.path, score);
            }
        }
        // `_points_somewhere`.
        let mut somewhere = true;
        if let Some(margin) = self.semantic_margin.as_ref().filter(|_| by_meaning.len() >= self.least_pages) {
            let best = by_meaning.values().copied().fold(f64::NEG_INFINITY, f64::max);
            let over = best - middle(by_meaning.values()) - floor(margin)?;
            if best >= semantic && over.abs() <= 2.0 * near {
                return Err(Reason::VectorLane);
            }
            somewhere = over >= 0.0;
        }
        let mut by_words: HashMap<String, f64> = HashMap::new();
        if pages.iter().any(|page| !by_meaning.contains_key(page.path.as_str())) {
            let language = &recall.language;
            let reach = Reach::new(recall.reader, recall.pages, language, recall.frame.leads.reach(), &recall.asked.turn, &[]);
            by_words.extend(reach.among(&pages.iter().map(|page| page.path.clone()).collect())?);
        }
        let said = spoken(&recall.asked.turn);
        let mut selected = Vec::new();
        for page in pages {
            let named = !said.is_empty() && self.names(&page.domain)?.iter().any(|name| spoken(name) == said);
            let (route, score, floor) = match (by_meaning.get(page.path.as_str()), by_words.get(&page.path)) {
                _ if named => (Route::Named, 1.0, 1.0),
                (Some(_), _) if !somewhere => continue,
                (Some(score), _) => (Route::Meaning, *score, semantic),
                (None, Some(score)) => (Route::Words, *score, lexical),
                (None, None) => continue,
            };
            let strength = if floor > 0.0 { score / floor } else { f64::INFINITY };
            if score >= floor {
                selected.push((page, Chosen { route, score, strength }));
            }
        }
        selected.sort_by(|(one, first), (other, second)| {
            (first.route.cmp(&second.route))
                .then(second.strength.total_cmp(&first.strength))
                .then(second.score.total_cmp(&first.score))
                .then(one.path.cmp(&other.path))
        });
        // Two pages that score alike can stand in either order.
        if selected.windows(2).any(|pair| {
            let [(_, first), (_, second)] = pair else { return false };
            [first.route, second.route] == [Route::Meaning; 2] && first.score - second.score <= 2.0 * near
        }) {
            return Err(Reason::VectorLane);
        }
        Ok((selected, if by_meaning.is_empty() { "lexical" } else { "semantic" }))
    }

    /// `read`, from the selected pages.
    fn read<'r>(&'r self, pages: Selected<'r>, profiled: &BTreeMap<&'r str, Vec<&'r Page>>) -> Reading<'r> {
        let mut candidates = Vec::new();
        if self.most_subjects > 0 {
            let named = self.subjects.iter().flat_map(|subject| subject.domains.iter().map(String::as_str));
            add(&mut candidates, named.filter(|domain| profiled.contains_key(domain)));
        }
        let mut cut_subjects = candidates.split_off(self.most_subjects.min(candidates.len()));
        let subjects = candidates;
        // A domain with several pages keeps the reading of its strongest one.
        let mut selected: Vec<(&str, Chosen)> = Vec::new();
        for (page, chosen) in pages {
            if selected.iter().all(|(known, _)| *known != page.domain) {
                selected.push((&page.domain, chosen));
            }
        }
        // A subject's domain takes no place of the turn's own.
        let mut named: Vec<&str> =
            selected.iter().map(|(domain, _)| *domain).filter(|domain| !subjects.contains(domain)).collect();
        let cut_selected = named.split_off(self.most_domains.unwrap_or(usize::MAX).min(named.len()));
        let mut touched = Vec::new();
        let direct = selected.iter().map(|(domain, _)| *domain);
        add(&mut touched, direct.filter(|domain| named.contains(domain) || subjects.contains(domain)));
        add(&mut touched, subjects.iter().copied());
        cut_subjects.retain(|domain| !touched.contains(domain));
        Reading { selected, subjects, cut_subjects, cut_selected, touched }
    }

    /// `_with_ancestors`.
    fn with_above<'r>(&'r self, touched: &[&'r str]) -> Result<Vec<&'r str>, Reason> {
        let mut ordered = Vec::new();
        for domain in touched {
            add(&mut ordered, [*domain]);
            add(&mut ordered, self.domain(domain)?.above.iter().map(String::as_str));
        }
        Ok(ordered)
    }

    fn domain(&self, domain: &str) -> Result<&Domain, Reason> {
        self.domains.get(domain).ok_or(Reason::PageUnported)
    }

    /// `Reading.basis_of`.
    fn basis(&self, domain: &str, reading: &Reading) -> Result<J, Reason> {
        if let Some((_, chosen)) = reading.selected.iter().find(|(known, _)| *known == domain) {
            let (route, floor) = match chosen.route {
                Route::Named => return Ok(J::obj([("route", J::str("named"))])),
                Route::Meaning => ("semantic", &self.semantic_floor),
                Route::Words => ("lexical", &self.lexical_floor),
            };
            let score = format!("{:.3}", chosen.score).parse().map_err(|_| Reason::StoreError)?;
            let floor = match floor.as_i64() {
                Some(floor) => J::Int(floor),
                None => J::Float(floor.as_f64().ok_or(Reason::BadFrame)?),
            };
            return Ok(J::obj([("route", J::str(route)), ("score", J::Float(score)), ("floor", floor)]));
        }
        if reading.subjects.contains(&domain) {
            return Ok(J::obj([("route", J::str("subject"))]));
        }
        for touched in &reading.touched {
            if self.domain(touched)?.above.iter().any(|above| above == domain) {
                return Ok(J::obj([("route", J::str("ancestor")), ("of", J::str(*touched))]));
            }
        }
        let cut = reading.cut_subjects.contains(&domain);
        Ok(if cut { J::obj([("route", J::str("subject"))]) } else { J::Null })
    }

    /// An entry of the block: `fields`, why its domain is there, and the subjects that brought it (`_attribute`).
    fn entry<'f>(
        &self,
        fields: impl IntoIterator<Item = (&'f str, J)>,
        domain: &str,
        reading: &Reading,
    ) -> Result<J, Reason> {
        let mut entry: Vec<(&str, J)> = fields.into_iter().collect();
        entry.push(("basis", self.basis(domain, reading)?));
        // A cut domain that is served as one above another is there for that reason alone.
        let above = self.with_above(&reading.touched)?;
        let cut = reading.cut_subjects.contains(&domain) && !above.contains(&domain);
        if cut || reading.subjects.contains(&domain) {
            let subjects: Vec<J> = self
                .subjects
                .iter()
                .filter(|subject| subject.domains.iter().any(|known| known == domain))
                .map(|subject| J::obj([("label", J::str(&subject.label)), ("how", J::str(&subject.how))]))
                .collect();
            if !subjects.is_empty() {
                entry.push(("subjects", J::Arr(subjects)));
            }
        }
        Ok(J::obj(entry))
    }

    /// `_within`: each line that fits, with its words where they are cut. No line stands for a profile that is only named.
    fn within(&self, profiles: &[&Profile]) -> Vec<Vec<Option<String>>> {
        let costs: Vec<Vec<i64>> = profiles
            .iter()
            .map(|one| {
                let lines = one.served.lines.iter();
                lines.map(|(line, due)| printed(one.label, line, &line.text, due.as_deref()) + 1).collect()
            })
            .collect();
        let least: Vec<i64> =
            costs.iter().map(|lines| self.each.min(lines.iter().map(|cost| LEAST.min(*cost)).sum())).collect();
        let mut shown = profiles.len();
        while shown > 1 && least[..shown].iter().sum::<i64>() > self.total {
            shown -= 1;
        }
        let mut total = self.total;
        let mut kept: Vec<Vec<Option<String>>> = vec![Vec::new(); profiles.len()];
        for place in 0..shown {
            let profile = profiles[place];
            let mut room = self.each.min(total - least[place + 1..shown].iter().sum::<i64>());
            let limit = common_limit(&costs[place], room).map(|limit| limit.max(LEAST) - 1);
            for (line, due) in &profile.served.lines {
                let due = due.as_deref();
                let cut = limit.and_then(|limit| shortened(profile.label, line, due, limit));
                let cost = printed(profile.label, line, cut.as_deref().unwrap_or(&line.text), due) + 1;
                if cost > room {
                    break;
                }
                room -= cost;
                total -= cost;
                kept[place].push(cut);
            }
        }
        kept
    }

    /// `_profile`: the lines of one domain, all of them whole. None when it has none to serve.
    fn profile(&self, domain: &str, lines: Option<Vec<Line>>, today: (u32, u32, u32)) -> Result<Option<Profile<'_>>, Reason> {
        let label = self.domain(domain)?.label.as_str();
        let served = session::serve(lines.unwrap_or_default(), today, i64::MAX, |_, _| 0);
        if served.lines.is_empty() && served.omitted == 0 {
            return Ok(None);
        }
        let mut profile = Profile { label, served, generation: String::new() };
        profile.generation = digest(&J::obj(profile.entry(domain, String::new())))?;
        Ok(Some(profile))
    }

    /// `meanings_for`: the meaning of each category that a line carries.
    fn meant<'m>(&'m self, served: &'m Served) -> Result<Vec<Meant<'m>>, Reason> {
        let mut found = Vec::new();
        for (line, _) in &served.lines {
            let mut categories = Vec::new();
            add(&mut categories, line.categories.iter().map(String::as_str));
            for category in categories {
                if self.by_page.contains(category) {
                    return Err(Reason::PageUnported);
                }
                let meaning = self.meanings.get(category).map_or("", String::as_str);
                found.push((line.reference.as_str(), category, meaning));
            }
        }
        Ok(found)
    }

    /// `_define`: whole definitions within `room`, and how many did not fit. None when no line has a category.
    fn define(&self, shown: &[Profile], room: i64) -> Result<Option<(Vec<J>, i64)>, Reason> {
        let mut groups: Vec<(&str, &str, Vec<&str>)> = Vec::new();
        for profile in shown {
            for (reference, category, meaning) in self.meant(&profile.served)? {
                // A page reads its categories in one way, so its own reference covers all of its lines.
                let page = reference.split('#').next().unwrap_or_default();
                match groups.iter_mut().find(|(known, held, _)| *known == category && *held == meaning) {
                    Some((.., pages)) => add(pages, [page]),
                    None => groups.push((category, meaning, vec![page])),
                }
            }
        }
        if groups.is_empty() {
            return Ok(None);
        }
        let mut definitions = Vec::new();
        let mut cost = length(FRAME) + 1;
        let mut left_out = 0;
        for (category, meaning, references) in groups.into_iter().filter(|(_, meaning, _)| !meaning.is_empty()) {
            // A caller may still hold what another page means by a category of its own.
            let own = !self.shared.contains(category);
            let named: Vec<String> =
                references.iter().filter(|_| own).map(|reference| format!("[{reference}]")).collect();
            let text = collapsed(&format!("{category}: {meaning} {}", named.join(" ")));
            let piece = length(&text) + if definitions.is_empty() { 0 } else { length(SEPARATOR) };
            if cost + piece > room {
                left_out += 1;
                continue;
            }
            let mut item = vec![("category", J::str(category)), ("definition", J::str(meaning))];
            if own {
                item.push(("refs", J::Arr(references.into_iter().map(J::str).collect())));
            }
            definitions.push(J::obj(item));
            cost += piece;
        }
        Ok(Some((definitions, left_out)))
    }
}

impl Profile<'_> {
    fn entry(&self, domain: &str, generation: String) -> [(&'static str, J); 7] {
        let lines = self.served.lines.iter().map(|(line, due)| item(line, due.as_deref())).collect();
        [
            ("domain", J::str(domain)),
            ("label", J::str(self.label)),
            ("generation", J::Str(generation)),
            ("state", J::str("ready")),
            ("lines", J::Arr(lines)),
            ("omitted", J::Int(self.served.omitted)),
            ("expired", J::Int(self.served.expired)),
        ]
    }
}

/// `vocabulary_resolution.profile_scope`: the one registered domain that a page's topics name.
fn place(topics: &[String], placement: &Placement) -> Result<Option<String>, Reason> {
    let mut found: BTreeSet<&String> = BTreeSet::new();
    for topic in topics {
        match placement.domain(topic)? {
            Some(domain) => found.insert(domain),
            None => return Ok(None),
        };
    }
    Ok(if found.len() == 1 { found.first().map(|domain| (*domain).clone()) } else { None })
}

/// `domain_profile_selection.spoken`.
fn spoken(text: &str) -> String {
    let words: String = casefold(text).chars().map(|letter| if is_alnum(letter) { letter } else { ' ' }).collect();
    words.split_whitespace().collect::<Vec<_>>().join(" ")
}

/// `statistics.median` of at least one score.
fn middle<'s>(scores: impl Iterator<Item = &'s f64>) -> f64 {
    let mut sorted: Vec<f64> = scores.copied().collect();
    sorted.sort_unstable_by(f64::total_cmp);
    let half = sorted.len() / 2;
    if sorted.len() % 2 == 1 { sorted[half] } else { (sorted[half - 1] + sorted[half]) / 2.0 }
}

/// Add what the list does not hold yet.
fn add<'s>(ordered: &mut Vec<&'s str>, more: impl IntoIterator<Item = &'s str>) {
    for one in more {
        if !ordered.contains(&one) {
            ordered.push(one);
        }
    }
}

/// `domain_profiles.item_line`.
fn written(label: &str, line: &Line, due: Option<&str>) -> String {
    format!("{} [{}]", printed_line(label, line, &line.text, due), collapsed(&line.reference))
}

/// The same without the reference, for a line that holds `text`.
fn printed_line(label: &str, line: &Line, text: &str, due: Option<&str>) -> String {
    let categories =
        if line.categories.is_empty() { String::new() } else { format!("[{}] ", line.categories.join(", ")) };
    let due = due.map(|day| format!(" (review due {day})")).unwrap_or_default();
    format!("- profile {}: {}", collapsed(label), collapsed(&format!("{categories}{text}{due}")))
}

/// `domain_profiles._printed_chars`.
fn printed(label: &str, line: &Line, text: &str, due: Option<&str>) -> i64 {
    length(&printed_line(label, line, text, due))
}

/// `domain_profiles._common_limit`.
fn common_limit(costs: &[i64], room: i64) -> Option<i64> {
    let mut sorted = costs.to_vec();
    sorted.sort_unstable();
    let mut left = room;
    for (place, cost) in sorted.iter().enumerate() {
        let waiting = (sorted.len() - place) as i64;
        if cost * waiting > left {
            return Some(left.max(0) / waiting);
        }
        left -= cost;
    }
    None
}

/// `domain_profiles._shortened`: the words of a line that prints more than `limit` characters. None for a line that stays.
fn shortened(label: &str, line: &Line, due: Option<&str>, limit: i64) -> Option<String> {
    let cost = printed(label, line, &line.text, due);
    if cost <= limit {
        return None;
    }
    let text: Vec<char> = collapsed(&line.text).chars().collect();
    let room = text.len() as i64 - (cost - limit) - length(MARK);
    let mut room = usize::try_from(room).ok().filter(|room| *room > 0)?;
    let tail: String = text[text.len() - room / 2..].iter().collect();
    let kept = CLOSING.find(&tail).map_or("", |found| found.as_str());
    room -= kept.chars().count();
    let head = &text[..(room + 1).min(text.len())];
    let sentence = (1..=head.len()).rev().find(|end| match head[end - 1] {
        '.' | '!' | '?' | ';' => head.get(*end).is_some_and(|next| *next == ' '),
        '。' | '！' | '？' | '；' => true,
        _ => false,
    });
    let word = || head.iter().rposition(|letter| *letter == ' ').filter(|end| *end > 0).unwrap_or(room);
    let end = sentence.filter(|end| end * 2 >= room).unwrap_or_else(word);
    let start: String = text[..end].iter().collect();
    Some(format!("{}{MARK}{kept}", start.trim_end()))
}
