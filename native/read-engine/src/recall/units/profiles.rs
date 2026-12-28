//! The profiles of the domains that the turn touches (`domain_profiles.read` and `compile_block`, and
//! `domain_profile_selection.select`).

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};

use serde::Deserialize;
use serde_json::{Number, Value};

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

/// `read_engine_recall_units._domain_profiles`.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Profiles {
    enabled: bool,
    about: String,
    semantic_floor: Number,
    lexical_floor: Number,
    /// How many domains the turn selects, and how many the subjects add.
    most_domains: usize,
    most_subjects: usize,
    /// The forms in which a profile is served, the fullest first: the characters of one profile and of all of them.
    forms: Vec<(i64, i64)>,
    /// How many profiles without room the block names. None names each.
    named: Option<usize>,
    /// Whether the connector serves the full authored sentence, including its suffixes.
    authored: bool,
    domains: HashMap<String, Domain>,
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
}

/// A project that the request works on.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Subject {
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

/// The reading that selected a page (`PageReading`).
#[derive(Clone)]
struct Chosen {
    by_meaning: bool,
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

/// The profile of one domain, before the block's own bound.
struct Profile<'r> {
    label: &'r str,
    served: Served,
    generation: String,
}

/// A line's reference with the meaning of one of its categories.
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
        let (selected, evidence) = self.select(recall, &pages)?;
        let reading = self.read(selected, &by_domain);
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

        let domains: BTreeMap<&String, &str> = order
            .iter()
            .chain(&cut)
            .flat_map(|domain| by_domain[domain].iter().map(|page| (&page.path, *domain)))
            .collect();
        let session = Session::new(recall, &self.session)?.with_authored_text(self.authored);
        let admitted = session.admit(domains.keys().copied(), |page| {
            Ok(self.session.profile(page)?
                && place(&page.declared("topics")?, &recall.frame.placement)?.as_deref() == domains.get(&page.path).copied())
        })?;
        let mut lines: HashMap<&str, Vec<Line>> = HashMap::new();
        for line in admitted.lines {
            let domain = *domains.get(&line.path).ok_or(Reason::StoreError)?;
            lines.entry(domain).or_default().push(line);
        }

        let (mut profiles, mut omitted) = (Vec::new(), Vec::new());
        let mut held = Vec::new();
        let mut shown: Vec<Profile> = Vec::new();
        let mut used = 0;
        // The fullest form that still has room, and the characters that hold until it has none.
        let (mut open, mut limit) = (0, self.forms.first().ok_or(Reason::BadFrame)?.1);
        let unfit = |domain: &str, label: &str, draft: &mut Draft| -> Result<J, Reason> {
            let page = by_domain[domain][0];
            draft.records.push(Record {
                path: page.path.clone(),
                unit: page.reference.clone(),
                revision: recall.pages.revision(&page.path)?,
                fragment: format!("[{}]", page.reference),
                whole: false,
            });
            let named = [("domain", J::str(domain)), ("label", J::str(label)), ("ref", J::str(&page.reference))];
            self.entry(named, domain, &reading)
        };
        'domains: for domain in order {
            let lines = lines.remove(domain).unwrap_or_default();
            let mut label = "";
            for (form, (each, _)) in self.forms.iter().enumerate() {
                let Some(mut profile) = self.profile(domain, &lines, session.today, *each)? else { continue 'domains };
                label = profile.label;
                if profile.served.lines.is_empty() {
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
                    profiles.push(self.entry(unchanged, domain, &reading)?);
                    continue 'domains;
                }
                if form < open {
                    continue;
                }
                let texts: Vec<String> =
                    profile.served.lines.iter().map(|(line, due)| written(profile.label, line, due.as_deref())).collect();
                let cost: i64 = texts.iter().map(|line| length(line) + 1).sum();
                if used + cost > limit {
                    // A weaker profile never passes over a stronger one that did not fit. It has the next form alone.
                    open = form + 1;
                    limit = self.forms.get(open).map_or(limit, |(_, total)| limit.max(used + total));
                    continue;
                }
                used += cost;
                for ((line, _), fragment) in profile.served.lines.iter().zip(texts) {
                    draft.records.push(Record {
                        path: line.path.clone(),
                        unit: line.reference.clone(),
                        revision: line.revision,
                        fragment,
                        whole: false,
                    });
                }
                held.push((domain.to_owned(), profile.generation.clone()));
                profiles.push(self.entry(profile.entry(domain, profile.generation.clone()), domain, &reading)?);
                shown.push(profile);
                continue 'domains;
            }
            omitted.push(unfit(domain, label, draft)?);
        }
        for domain in &cut {
            let lines = lines.remove(domain).unwrap_or_default();
            if let Some(profile) = self.profile(domain, &lines, session.today, self.forms[0].0)? {
                omitted.push(unfit(domain, profile.label, draft)?);
            }
        }
        let state = if profiles.is_empty() && omitted.is_empty() { "empty" } else { "ready" };
        // The records of all of them stay: the count of those without a name rests on their pages too.
        let more = self.named.map_or(0, |most| omitted.split_off(most.min(omitted.len())).len());
        let mut block = vec![
            ("state", J::str(state)),
            ("profiles", J::Arr(profiles)),
            ("omitted", J::Arr(omitted)),
            ("selection", J::str(evidence)),
        ];
        if more > 0 {
            block.push(("omitted_more", J::Int(i64::try_from(more).map_err(|_| Reason::StoreError)?)));
        }
        if let Some((definitions, left_out)) = self.define(&shown, limit - used)? {
            block.extend([("category_definitions", J::Arr(definitions)), ("definitions_omitted", J::Int(left_out))]);
        }
        if !shown.is_empty() {
            block.push(("about", J::str(&self.about)));
        }
        let reached = reached.into_iter().map(str::to_owned).collect();
        draft.put("domain_profiles", J::obj(block))?;
        draft.hold(HeldProfiles(held));
        draft.hold(Touched(reached));
        Ok(())
    }
}

impl Profiles {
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
        let mut rows = statement.query([]).map_err(lost)?;
        let mut pages: Vec<Page> = Vec::new();
        while let Some(row) = rows.next().map_err(lost)? {
            let entry: String = row.get(0).map_err(lost)?;
            let declared: Vec<String> = topics
                .query_map([entry], |row| row.get(0))
                .and_then(|rows| rows.collect())
                .map_err(lost)?;
            let Some(domain) = place(&declared, &recall.frame.placement)? else { continue };
            let path: String = row.get(1).map_err(lost)?;
            let reference: Option<String> = row.get(2).map_err(lost)?;
            let reference = reference.filter(|reference| !reference.is_empty()).unwrap_or_else(|| path.clone());
            pages.push(Page { path, reference, domain });
        }
        Ok(pages)
    }

    /// `select`: the pages that reach the floor of the one reading that scored them, the strongest first, and the
    /// evidence that was read.
    fn select<'p>(&self, recall: &Recall, pages: &'p [Page]) -> Result<(Vec<(&'p Page, Chosen)>, &'static str), Reason> {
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
        let mut by_words: HashMap<String, f64> = HashMap::new();
        if pages.iter().any(|page| !by_meaning.contains_key(page.path.as_str())) {
            let language = &recall.language;
            let reach = Reach::new(recall.reader, recall.pages, language, recall.frame.leads.reach(), &recall.asked.turn, &[]);
            by_words.extend(reach.among(&pages.iter().map(|page| page.path.clone()).collect())?);
        }
        let mut chosen = Vec::new();
        for page in pages {
            let (by_meaning, score, floor) = match by_meaning.get(page.path.as_str()) {
                Some(score) => (true, *score, semantic),
                None => match by_words.get(&page.path) {
                    Some(score) => (false, *score, lexical),
                    None => continue,
                },
            };
            if score >= floor {
                let strength = if floor > 0.0 { score / floor } else { f64::INFINITY };
                chosen.push((page, Chosen { by_meaning, score, strength }));
            }
        }
        chosen.sort_by(|(one, first), (other, second)| {
            (second.by_meaning.cmp(&first.by_meaning))
                .then(second.strength.total_cmp(&first.strength))
                .then(second.score.total_cmp(&first.score))
                .then(one.path.cmp(&other.path))
        });
        // Two pages that score alike can stand in either order.
        if chosen.windows(2).any(|pair| pair[1].1.by_meaning && pair[0].1.score - pair[1].1.score <= 2.0 * near) {
            return Err(Reason::VectorLane);
        }
        Ok((chosen, if by_meaning.is_empty() { "lexical" } else { "semantic" }))
    }

    /// `read`, from the selected pages.
    fn read<'r>(&'r self, pages: Vec<(&'r Page, Chosen)>, profiled: &BTreeMap<&'r str, Vec<&'r Page>>) -> Reading<'r> {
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
        let cut_selected = named.split_off(self.most_domains.min(named.len()));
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
            let (route, floor) = match chosen.by_meaning {
                true => ("semantic", &self.semantic_floor),
                false => ("lexical", &self.lexical_floor),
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
        if reading.cut_subjects.contains(&domain) {
            return Ok(J::obj([("route", J::str("subject"))]));
        }
        Ok(J::Null)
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

    /// `_profile`: the lines of one domain within `each` characters. None when it has none to serve.
    fn profile(&self, domain: &str, lines: &[Line], today: (u32, u32, u32), each: i64) -> Result<Option<Profile<'_>>, Reason> {
        let label = self.domain(domain)?.label.as_str();
        let served = session::serve(lines.to_vec(), today, each, |line, due| length(&written(label, line, due)));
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
                match groups.iter_mut().find(|(known, held, _)| *known == category && *held == meaning) {
                    Some((.., references)) => references.push(reference),
                    None => groups.push((category, meaning, vec![reference])),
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
    let categories =
        if line.categories.is_empty() { String::new() } else { format!("[{}] ", line.categories.join(", ")) };
    let due = due.map(|day| format!(" (review due {day})")).unwrap_or_default();
    let body = collapsed(&format!("{categories}{}{due}", line.text));
    format!("- profile {}: {body} [{}]", collapsed(label), collapsed(&line.reference))
}
