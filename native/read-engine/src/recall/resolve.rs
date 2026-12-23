//! Which anchors a turn names, and how surely (`working_set_resolve.candidates_for` and `resolve`).
//!
//! An anchor is held by its id, with its page as a reference; nothing here reads a page.

use std::cmp::Reverse;
use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};

use serde::Deserialize;

use crate::protocol::Reason;
use crate::search::rank::registry_token;

use super::anchors::{Anchor, Anchors};
use super::tokens::{name, script, tokens, unpossessed};
use super::turn::{breaking, cased_word, cued, Language, Turn};

type Set = BTreeSet<String>;
type Span = (usize, usize);

/// `read_engine_recall_state._resolution`.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// The vault's stopwords, which its conventions may extend.
    stopwords: HashSet<String>,
    /// How many shared words of a name say as much as the name.
    least_words: usize,
    /// How many anchors may share a word that still names one.
    most_sharing: i64,
    most_anchors: usize,
    most_explicit: usize,
    /// How many senses a question to the user offers.
    pub most_choices: usize,
    /// The words of a turn that call for a category of anchor, with the categories.
    cues: Vec<(Vec<String>, Vec<String>)>,
    /// Each phrase that names a relationship to the owner: its role and its words.
    kin: HashMap<String, (String, Vec<String>)>,
    /// The role that a written `relationship` stands for.
    roles: HashMap<String, String>,
    /// The entity types of a person.
    persons: HashSet<String>,
    /// The kinds of anchor whose shared bare name is a question to the turn.
    bare_name_kinds: Vec<String>,
}

/// Kinds of evidence, one bit each, in the order of `EVIDENCE_KINDS`.
#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct Evidence(u16);

macro_rules! kinds {
    ($($name:ident = $text:literal),* $(,)?) => {
        #[allow(non_camel_case_types, clippy::upper_case_acronyms)]
        enum Place { $($name),* }
        impl Evidence {
            $(pub const $name: Evidence = Evidence(1 << Place::$name as u16);)*
            pub const NAMES: &'static [&'static str] = &[$($text),*];
        }
    };
}

kinds! {
    EXACT_ALIAS = "exact_alias",
    LEXICAL_OVERLAP = "lexical_overlap",
    RARE_TERM = "rare_term",
    VECTOR_BAND = "vector_band",
    CATEGORY_MATCH = "category_match",
    CLAIMS_MATCH = "claims_match",
    RETRIEVAL = "retrieval",
    GRAPH_CORROBORATION = "graph_corroboration",
    USAGE_PRIOR = "usage_prior",
    RECENCY = "recency",
    CONTINUITY = "continuity",
    CONVERSATION = "conversation",
    AGENT_CHOICE = "agent_choice",
}

impl Evidence {
    const ALONE: Evidence = Evidence::EXACT_ALIAS.and(Evidence::AGENT_CHOICE);
    /// What a focus can reach an anchor by (`FOCUS_KINDS`).
    pub const NAMING: Evidence =
        Evidence::EXACT_ALIAS.and(Evidence::LEXICAL_OVERLAP).and(Evidence::CLAIMS_MATCH);
    /// What the words themselves say of an anchor.
    pub const WORDED: Evidence = Evidence::NAMING.and(Evidence::RARE_TERM);
    pub const CONTACT: Evidence = Evidence::WORDED.and(Evidence::RETRIEVAL).and(Evidence::VECTOR_BAND);
    const NAMED_BEFORE: Evidence = Evidence::CONTINUITY.and(Evidence::CONVERSATION);
    /// What must have reached a partial anchor for a packet to list it.
    pub const LISTED: Evidence = Evidence::WORDED.and(Evidence::NAMED_BEFORE);

    pub const fn and(self, other: Evidence) -> Evidence {
        Evidence(self.0 | other.0)
    }

    pub const fn of(self, other: Evidence) -> Evidence {
        Evidence(self.0 & other.0)
    }

    pub const fn without(self, other: Evidence) -> Evidence {
        Evidence(self.0 & !other.0)
    }

    pub const fn has(self, other: Evidence) -> bool {
        self.0 & other.0 != 0
    }

    fn add(&mut self, other: Evidence) {
        self.0 |= other.0;
    }

    pub fn names(self) -> impl Iterator<Item = &'static str> {
        Evidence::NAMES.iter().enumerate().filter(move |(at, _)| self.0 & (1 << at) != 0).map(|(_, name)| *name)
    }

    /// `_status_for_evidence`: whether the kinds name the anchor, only point at it, or say nothing (None).
    fn status(self, partial_name: bool) -> Option<Status> {
        let deciding = self.without(Evidence::USAGE_PRIOR).without(Evidence::RECENCY);
        let contact = deciding.of(Evidence::CONTACT);
        let named = deciding.has(Evidence::ALONE)
            || (deciding.has(Evidence::LEXICAL_OVERLAP.and(Evidence::CLAIMS_MATCH)) && deciding.0.count_ones() >= 2)
            || (deciding.has(Evidence::RARE_TERM) && contact != Evidence::RARE_TERM)
            || (!partial_name && deciding.has(Evidence::NAMED_BEFORE) && contact.0 != 0);
        match (named, self.has(Evidence::RECENCY) && !self.has(Evidence::CONTACT)) {
            (true, _) => Some(Status::Resolved),
            (false, true) => None,
            (false, false) => (deciding.0 != 0).then_some(Status::Partial),
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Status {
    Resolved,
    Partial,
}

/// The words by which an anchor may be named (`row_lexicon`).
pub struct Lexicon {
    names: Set,
    name_terms: Set,
    terms: Set,
    /// The words that alone are one of its names, or the name of its file.
    whole: Set,
    /// The name that the index did not give it, for this request alone (`short_name`).
    short: Option<String>,
}

impl Lexicon {
    fn of(row: &Anchor, short: Option<&String>, language: &Language) -> Lexicon {
        let term = |word: &String| language.term(word);
        let written = [&row.title].into_iter().chain(&row.aliases).chain(short);
        let joined = written.clone().map(String::as_str).collect::<Vec<_>>().join(" ");
        let file = row.path.rsplit('/').next().unwrap_or_default();
        let file = file.rfind('.').filter(|&dot| dot > 0 && dot + 1 < file.len()).map_or(file, |dot| &file[..dot]);
        let single = |text: &str| match tokens(&name(text)).as_slice() {
            [word] => term(word),
            _ => None,
        };
        Lexicon {
            names: [name(&row.title)]
                .into_iter()
                .chain(row.aliases.iter().chain(short).cloned())
                .filter(|name| !name.is_empty())
                .collect(),
            name_terms: tokens(&name(&joined)).iter().filter_map(term).collect(),
            terms: row.terms.iter().filter_map(term).collect(),
            whole: written.map(String::as_str).chain([file]).filter_map(single).collect(),
            short: short.cloned(),
        }
    }
}

/// The names of every anchor, as this language reads them, in the order of the anchors.
pub struct Names {
    lexicons: Vec<Lexicon>,
    /// The names that a longer run of their script may hold.
    runs: Vec<String>,
    /// The anchors that a phrase for a relationship stands for.
    holders: HashMap<String, Vec<usize>>,
}

impl Names {
    /// `short` are the names that some anchors have beside those of the index, by the anchor's place.
    pub fn of(anchors: &Anchors, short: &HashMap<usize, String>, language: &Language, rules: &Rules) -> Names {
        let mut held: HashMap<&str, Vec<usize>> = HashMap::new();
        for (at, row) in anchors.rows.iter().enumerate() {
            if let Some(role) = rules.roles.get(&row.relationship) {
                held.entry(role).or_default().push(at);
            }
        }
        let named = |(phrase, (role, _)): (&String, &(String, Vec<String>))| {
            held.get(role.as_str()).map(|holders| (phrase.clone(), holders.clone()))
        };
        let lexicon = |(at, row)| Lexicon::of(row, short.get(&at), language);
        let lexicons: Vec<Lexicon> = anchors.rows.iter().enumerate().map(lexicon).collect();
        let runs = lexicons.iter().flat_map(|lexicon| &lexicon.names);
        Names {
            runs: runs.filter(|name| script(name).is_some() && name.chars().nth(1).is_some()).cloned().collect(),
            lexicons,
            holders: rules.kin.iter().filter_map(named).collect(),
        }
    }

    /// The short name of the anchor at this place.
    pub fn short(&self, at: usize) -> Option<&String> {
        self.lexicons[at].short.as_ref()
    }
}

/// `CandidateFacts` and `ResolvedAnchor`: an anchor that the turn reaches, and by what.
#[derive(Clone, Debug)]
pub struct Candidate<'a> {
    pub row: &'a Anchor,
    pub evidence: Evidence,
    pub status: Status,
    /// The names that the turn spells out, and the words of them that it says.
    phrases: Set,
    spelled: Set,
    /// The words of its name that the turn says, where they stand together, and the best such place.
    contact: Set,
    span: Option<Span>,
    spans: Vec<Span>,
    /// The part of the message that names it, and whether its name stands in the focus alone.
    pub segment: &'static str,
    from_focus: bool,
    capitalised: bool,
    lower_case: bool,
    retrieved: bool,
    /// The words of a name that the turn says only in part.
    pub partial: Set,
}

impl Candidate<'_> {
    /// `anchor_ref`.
    pub fn reference(&self) -> &str {
        let row = self.row;
        row.reference.as_deref().filter(|r| !r.is_empty()).unwrap_or(if row.path.is_empty() { &row.id } else { &row.path })
    }

    /// The words of the turn that already stand for this anchor.
    pub fn consumed(&self) -> impl Iterator<Item = &str> {
        self.contact.iter().map(String::as_str).chain(self.phrases.iter().flat_map(|phrase| phrase.split_whitespace()))
    }

    fn status_without(&self, without: Evidence) -> Option<Status> {
        self.evidence.without(without).status(self.row.kind == "entity" && !self.partial.is_empty())
    }

    /// Add what the focus says of an anchor that the turn reaches too.
    pub fn join(&mut self, focus: Candidate, named: Evidence) {
        self.from_focus |= named.has(Evidence::EXACT_ALIAS) && !self.evidence.has(Evidence::EXACT_ALIAS);
        self.evidence.add(named);
        self.phrases.extend(focus.phrases);
        self.spelled.extend(focus.spelled);
    }

    pub fn order(&self) -> (bool, Reverse<u32>, bool, bool, &str) {
        let deciding = self.evidence.without(Evidence::USAGE_PRIOR);
        (
            !deciding.has(Evidence::ALONE),
            Reverse(deciding.without(Evidence::RECENCY).0.count_ones()),
            !self.evidence.has(Evidence::EXACT_ALIAS),
            !self.evidence.has(Evidence::USAGE_PRIOR),
            &self.row.id,
        )
    }

    /// `_band_yieldable`: the vector alone made more of a lower-case word than the word says.
    fn yields(&self) -> bool {
        self.evidence.has(Evidence::VECTOR_BAND)
            && self.status_without(Evidence::VECTOR_BAND) != Some(Status::Resolved)
            && self.lower_case
    }

    /// `_all_name_spans_inside`.
    fn inside(&self, wide: &Candidate) -> bool {
        let within = |a: Span, b: Span| a != b && b.0 <= a.0 && a.1 <= b.1;
        self.segment == wide.segment
            && !self.spans.is_empty()
            && self.spans.iter().all(|&span| wide.spans.iter().any(|&other| within(span, other)))
    }
}

/// What the turn's words say, with the words that a longer name uses up (`_consumed_turn_words`).
struct Said<'t> {
    turn: &'t Turn,
    phrases: Set,
    terms: Set,
    /// The terms that only two words together make.
    joined: Set,
    consumed: Set,
    /// The term of each word, None for a function word.
    folds: Vec<Option<String>>,
}

impl<'t> Said<'t> {
    fn of(turn: &'t Turn, names: &[Lexicon], language: &Language, rules: &Rules) -> Said<'t> {
        let words = &turn.tokens;
        let plain = |word: &String| !rules.stopwords.contains(word);
        let folds: Vec<Option<String>> =
            words.iter().map(|word| plain(word).then(|| language.term(word)).flatten()).collect();
        let capital = |word: &String| language.term(word).is_some_and(|term| turn.capitalised.contains(&term));
        let joins: Vec<(String, usize)> = (0..words.len().saturating_sub(1))
            .filter(|&at| plain(&words[at]) && plain(&words[at + 1]) && !turn.clauses.contains(&(at + 1)))
            .filter(|&at| capital(&words[at]) == capital(&words[at + 1]))
            .filter_map(|at| Some((language.term(&format!("{}{}", words[at], words[at + 1]))?, at)))
            .collect();
        let spoken: Set = folds.iter().flatten().cloned().collect();
        let mut terms = spoken.clone();
        terms.extend(joins.iter().map(|(joined, _)| joined.clone()));
        let joined = terms.difference(&spoken).cloned().collect();
        let mut phrases: Set = turn.phrases.iter().chain(words).cloned().collect();
        phrases.extend(words.iter().map(|word| unpossessed(word)).filter(|w| !rules.stopwords.contains(*w)).map(str::to_owned));

        let named = |joined: &String| names.iter().any(|lexicon| lexicon.name_terms.contains(joined));
        let inside: BTreeSet<usize> =
            joins.iter().filter(|(joined, _)| named(joined)).flat_map(|(_, at)| [*at, at + 1]).collect();
        let mut consumed = Set::new();
        if !inside.is_empty() {
            let spellings = |at: usize| [words[at].clone(), unpossessed(&words[at]).to_owned()];
            let outside = || (0..words.len()).filter(|at| !inside.contains(at));
            let kept: Set = outside().flat_map(spellings).collect();
            let kept_terms: Set = outside().filter_map(|at| language.term(&words[at])).collect();
            consumed = inside.iter().flat_map(|&at| spellings(at)).filter(|word| !kept.contains(word)).collect();
            for term in inside.iter().filter_map(|&at| language.term(&words[at])) {
                if !kept_terms.contains(&term) {
                    terms.remove(&term);
                }
            }
        }
        Said { turn, phrases, terms, joined, consumed, folds }
    }
}

/// `title_names`: whether the turn names a page by its title, as it would an anchor.
pub fn says_title(turn: &Turn, title: &str, language: &Language, rules: &Rules) -> bool {
    let named = [Lexicon::of(&Anchor { title: title.to_owned(), ..Anchor::default() }, None, language)];
    Said::of(turn, &named, language, rules).terms.intersection(&named[0].name_terms).count() >= rules.least_words.max(2)
}

/// What the lanes besides the turn's words say of the anchors.
pub struct Lanes<'l> {
    /// The anchors whose own words lie nearest to the turn.
    pub near: HashSet<String>,
    /// The pages that the turn's words find, and those that a member of the vault uses much.
    pub found: HashSet<String>,
    pub used: HashSet<String>,
    /// The page of the collection whose claims the text covers.
    pub claimed: Option<&'l str>,
    /// The pages among `.0` that the turn still finds without the words `.1`.
    pub without: &'l mut dyn FnMut(&Set, &Set) -> Result<HashSet<String>, Reason>,
}

/// `candidates_for`.
pub fn candidates<'a>(
    turn: &Turn,
    anchors: &'a Anchors,
    names: &Names,
    language: &Language,
    rules: &Rules,
    lanes: Lanes,
) -> Result<Vec<Candidate<'a>>, Reason> {
    // `_contained_names` is not ported.
    if turn.tokens.iter().any(|word| names.runs.iter().any(|name| name != word && word.contains(name.as_str()))) {
        return Err(Reason::NotPorted);
    }
    let said = Said::of(turn, &names.lexicons, language, rules);
    let mut wanted: HashSet<&str> = HashSet::new();
    for (cues, categories) in &rules.cues {
        for cue in cues {
            if cued(cue, &turn.tokens)? {
                wanted.extend(categories.iter().map(String::as_str));
                break;
            }
        }
    }
    // The anchors that a relationship names alone, and those that share one.
    let (mut sole, mut shared): (HashMap<usize, Set>, HashMap<usize, Set>) = (HashMap::new(), HashMap::new());
    for phrase in &said.phrases {
        if let Some(holders) = names.holders.get(phrase) {
            let into = if holders.len() == 1 { &mut sole } else { &mut shared };
            for at in holders {
                into.entry(*at).or_default().insert(phrase.clone());
            }
        }
    }
    let role_words = |phrases: Option<&Set>| -> Set {
        phrases.into_iter().flatten().flat_map(|phrase| rules.kin[phrase].1.iter().cloned()).collect()
    };
    let mut whole: HashSet<&str> = HashSet::new();
    let mut covered: HashSet<usize> = HashSet::new();
    let mut spelled: Vec<(Set, HashSet<usize>)> = Vec::with_capacity(names.lexicons.len());
    for (at, lexicon) in names.lexicons.iter().enumerate() {
        whole.extend(lexicon.whole.iter().map(String::as_str));
        let mut phrases: Set = lexicon.names.intersection(&said.phrases).cloned().collect();
        phrases.retain(|phrase| !said.consumed.contains(phrase));
        phrases.extend(sole.get(&at).into_iter().flatten().cloned());
        let own: HashSet<usize> = phrases
            .iter()
            .map(|phrase| phrase.split(' ').collect::<Vec<_>>())
            .filter(|words| words.len() >= 2)
            .flat_map(|words| places(&turn.tokens, &words))
            .flat_map(|(start, end)| start..end)
            .collect();
        covered.extend(&own);
        spelled.push((phrases, own));
    }

    let mut out: Vec<Candidate> = Vec::new();
    let mut dependent: Vec<(usize, &str, Set)> = Vec::new();
    for (at, (row, (phrases, own))) in anchors.rows.iter().zip(spelled).enumerate() {
        let lexicon = &names.lexicons[at];
        let mut evidence = Evidence::default();
        if !phrases.is_empty() {
            evidence.add(Evidence::EXACT_ALIAS);
        }
        let shared_name: Set = said.terms.intersection(&lexicon.name_terms).cloned().collect();
        let mut contact = Set::new();
        let mut partial = Set::new();
        if shared_name.len() >= 2 && said.terms.intersection(&lexicon.terms).count() >= rules.least_words {
            evidence.add(Evidence::LEXICAL_OVERLAP);
            contact = shared_name;
        } else if shared_name.len() == 1 {
            let only = shared_name.first().map(String::as_str).unwrap_or_default();
            let both: HashSet<String> = if turn.acronyms.is_empty() {
                HashSet::new()
            } else {
                language.title_acronyms(&row.title).intersection(&turn.acronyms).cloned().collect()
            };
            let rare = anchors.term_counts.get(only).is_some_and(|count| *count <= rules.most_sharing);
            let stands: Vec<usize> =
                (0..said.folds.len()).filter(|&at| said.folds[at].as_deref() == Some(only)).collect();
            let used_up =
                !stands.is_empty() && stands.iter().all(|place| covered.contains(place) && !own.contains(place));
            if rare && Language::telling(only, &both) && !used_up {
                evidence.add(Evidence::RARE_TERM);
                if phrases.is_empty() && !whole.contains(only) {
                    partial = shared_name.clone();
                }
                contact = shared_name;
            }
        }
        let shares: Set = role_words(shared.get(&at)).iter().filter_map(|word| language.term(word)).collect();
        if shared.contains_key(&at) {
            evidence.add(Evidence::RARE_TERM);
        }
        if lanes.near.contains(&row.id) {
            evidence.add(Evidence::VECTOR_BAND);
        }
        if lanes.claimed == Some(row.path.as_str()) {
            evidence.add(Evidence::CLAIMS_MATCH);
        }
        let found = !row.path.is_empty() && lanes.found.contains(&row.path);
        if found && partial.is_empty() && shares.is_empty() {
            evidence.add(Evidence::RETRIEVAL);
        }
        let depends = found && !evidence.has(Evidence::RETRIEVAL);
        if !evidence.has(Evidence::CONTACT) {
            continue;
        }
        if row.categories.iter().any(|category| wanted.contains(category.as_str())) {
            evidence.add(Evidence::CATEGORY_MATCH);
        }
        if !row.path.is_empty() && lanes.used.contains(&row.path) {
            evidence.add(Evidence::USAGE_PRIOR);
        }
        let (span, spans) = if contact.is_empty() || contact.iter().any(|word| said.joined.contains(word)) {
            (None, Vec::new())
        } else {
            spans(&said, rules, &lexicon.name_terms, &literal(turn, row, lexicon.short.as_ref()))
        };
        if depends {
            dependent.push((out.len(), &row.path, partial.union(&shares).cloned().collect()));
        }
        let named = |words: &HashSet<String>| contact.iter().any(|word| words.contains(word));
        out.push(Candidate {
            row,
            evidence,
            status: Status::Partial,
            spelled: match sole.get(&at) {
                Some(roles) => phrases
                    .difference(roles)
                    .flat_map(|phrase| phrase.split(' ').map(str::to_owned))
                    .chain(role_words(Some(roles)))
                    .collect(),
                None => phrases.iter().flat_map(|phrase| phrase.split(' ').map(str::to_owned)).collect(),
            },
            phrases,
            capitalised: named(&turn.capitalised),
            lower_case: !contact.is_empty()
                && turn.cased
                && contact.iter().all(|word| cased_word(word))
                && !named(&turn.capitalised_anywhere),
            contact,
            span,
            spans,
            segment: "turn",
            from_focus: false,
            retrieved: found,
            partial,
        });
    }
    let mut asked: BTreeMap<&Set, Set> = BTreeMap::new();
    for (_, path, words) in &dependent {
        asked.entry(words).or_default().insert((*path).to_owned());
    }
    for (words, pages) in asked {
        let still = (lanes.without)(&pages, words)?;
        for (at, _, _) in dependent.iter().filter(|(_, path, by)| by == words && still.contains(*path)) {
            out[*at].evidence.add(Evidence::RETRIEVAL);
        }
    }
    out.sort_by(|a, b| a.order().cmp(&b.order()));
    corroborate(&mut out, language);
    if std::env::var_os("EVERMATTER_TOLD").is_some() {
        let sorted = |set: &HashSet<String>| set.iter().cloned().collect::<BTreeSet<_>>().into_iter().collect::<Vec<_>>().join("|");
        eprintln!("TOLD CALL rows {} words {}", anchors.rows.len(), turn.tokens.join(" "));
        eprintln!("TOLD FOUND {}", sorted(&lanes.found));
        eprintln!("TOLD USED {}", sorted(&lanes.used));
        for item in &out {
            let counts: Vec<String> = item.contact.iter().map(|word| format!("{word}={:?}", anchors.term_counts.get(word))).collect();
            eprintln!(
                "TOLD ANCHOR {} {} [{}] <{}>", item.row.path, item.row.title,
                item.evidence.names().collect::<BTreeSet<_>>().into_iter().collect::<Vec<_>>().join(","), counts.join(",")
            );
        }
    }
    Ok(out)
}

/// `add_graph_corroboration`: an anchor whose neighbour the turn names by other words.
fn corroborate(candidates: &mut [Candidate], language: &Language) {
    let words: Vec<Set> = candidates
        .iter()
        .map(|item| {
            let spelled = item.spelled.iter().filter_map(|word| language.term(&word.to_lowercase()));
            item.contact.iter().cloned().chain(spelled).collect()
        })
        .collect();
    let (mut pages, mut neighbours): (HashMap<&str, Vec<usize>>, HashMap<&str, Vec<usize>>) = Default::default();
    for (at, item) in candidates.iter().enumerate().filter(|(_, item)| item.evidence.has(Evidence::WORDED)) {
        if !item.row.path.is_empty() {
            pages.entry(&item.row.path).or_default().push(at);
        }
        for path in &item.row.neighbourhood {
            neighbours.entry(path).or_default().push(at);
        }
    }
    let independent = |partner: usize, item: usize| {
        partner != item && (words[partner].is_empty() || !words[partner].is_subset(&words[item]))
    };
    let told: Vec<usize> = (0..candidates.len())
        .filter(|&at| {
            let row = candidates[at].row;
            let linking = neighbours.get(row.path.as_str()).filter(|_| !row.path.is_empty());
            let linked = row.neighbourhood.iter().filter_map(|path| pages.get(path.as_str()));
            linking.into_iter().chain(linked).flatten().any(|&partner| independent(partner, at))
        })
        .collect();
    for at in told {
        candidates[at].evidence.add(Evidence::GRAPH_CORROBORATION);
    }
}

/// One of several anchors that a word of the turn may mean.
#[derive(Clone, Debug, PartialEq)]
pub struct Sense {
    pub reference: String,
    pub title: String,
    pub kind: String,
}

/// `Resolution`.
pub struct Resolution<'a> {
    /// "resolved", "ambiguous" or "unresolved".
    pub status: &'static str,
    pub anchors: Vec<Candidate<'a>>,
    pub senses: Vec<Sense>,
}

/// `resolve`, for a turn that says more than a reference to what went before. `words` are the turn's, with those of its
/// focus.
pub fn resolve<'a>(
    candidates: Vec<Candidate<'a>>,
    words: &[String],
    turn: &Turn,
    language: &Language,
    rules: &Rules,
) -> Result<Resolution<'a>, Reason> {
    let mut anchors: Vec<Candidate> = candidates
        .into_iter()
        .filter_map(|item| Some(Candidate { status: item.status_without(Evidence::default())?, ..item }))
        .collect();
    anchors.sort_by(|a, b| a.order().cmp(&b.order()));
    let retrieved: HashSet<&str> = anchors
        .iter()
        .filter(|item| item.status == Status::Partial && item.retrieved)
        .map(|item| item.row.id.as_str())
        .collect();
    demote_scoped(&mut anchors, &scopes(turn, language));
    demote_subsumed(&mut anchors, words);
    let mut anchors = narrowed(anchors);

    let resolved: Vec<&Candidate> = anchors.iter().filter(|item| item.status == Status::Resolved).collect();
    let mut groups = competing(&resolved);
    let named = resolved.iter().any(|item| item.evidence.has(Evidence::ALONE));
    if !named {
        let rival = |item: &&Candidate| {
            item.status == Status::Partial
                && retrieved.contains(item.row.id.as_str())
                && item.evidence.of(Evidence::CONTACT) == Evidence::RARE_TERM
                && item.contact.len() == 1
                && item.segment == "turn"
                && item.span.is_some_and(|(start, end)| start < end)
                && resolved.iter().any(|peer| {
                    peer.row.kind == item.row.kind
                        && peer.contact == item.contact
                        && peer.segment == item.segment
                        && peer.span == item.span
                })
        };
        let wider: Vec<&Candidate> = resolved.iter().copied().chain(anchors.iter().filter(rival)).collect();
        groups.append(&mut competing(&wider));
    }
    let mut senses = Vec::new();
    let mut demoted: HashSet<String> = HashSet::new();
    for (kind, group) in &groups {
        if named && !group.iter().any(|item| item.evidence.has(Evidence::ALONE)) {
            demoted.extend(group.iter().map(|item| item.reference().to_owned()));
            continue;
        }
        let before: HashSet<&str> = group
            .iter()
            .filter(|item| item.evidence.has(Evidence::CONVERSATION))
            .map(|item| item.reference())
            .collect();
        if before.len() == 1 {
            demoted.extend(group.iter().map(|item| item.reference().to_owned()));
            demoted.retain(|reference| !before.contains(reference.as_str()));
        } else {
            senses.extend(told(kind, group));
        }
    }
    for item in anchors.iter_mut().filter(|item| demoted.contains(item.reference())) {
        item.status = Status::Partial;
    }
    let any = anchors.iter().any(|item| item.status == Status::Resolved);
    if !any && senses.is_empty() {
        senses = bare(&anchors, rules)?;
    }
    let status = match (senses.is_empty(), any) {
        (false, _) => "ambiguous",
        (true, true) => "resolved",
        (true, false) => "unresolved",
    };
    anchors.sort_by_key(|item| item.status != Status::Resolved);
    let explicit = |item: &&Candidate| {
        item.status == Status::Resolved
            && (item.evidence.has(Evidence::AGENT_CHOICE)
                || (item.evidence.has(Evidence::EXACT_ALIAS) && item.segment == "turn" && !item.from_focus))
    };
    let mut kept: HashSet<String> =
        anchors.iter().filter(explicit).take(rules.most_explicit).map(|item| item.row.id.clone()).collect();
    for item in &anchors {
        if kept.len() >= rules.most_anchors {
            break;
        }
        kept.insert(item.row.id.clone());
    }
    anchors.retain(|item| kept.contains(&item.row.id));
    senses.truncate(rules.most_choices);
    Ok(Resolution { status, anchors, senses })
}

/// `_phrase_spans`: where the turn says the words, possessive or not.
pub fn places<W: AsRef<str>>(said: &[String], words: &[W]) -> Vec<Span> {
    if words.is_empty() || words.len() > said.len() {
        return Vec::new();
    }
    let bare = |a: &str, b: &str| unpossessed(a) == unpossessed(b);
    said.windows(words.len())
        .enumerate()
        .filter(|(_, window)| {
            window.iter().zip(words).all(|(a, b)| a == b.as_ref())
                || window.iter().zip(words).all(|(a, b)| bare(a, b.as_ref()))
        })
        .map(|(start, window)| (start, start + window.len()))
        .collect()
}

fn joins(word: &str) -> bool {
    matches!(word, "and" | "or")
}

/// `_name_spans`: the longest run of the name's words in the turn, and every run that says as much.
fn spans(said: &Said, rules: &Rules, name: &Set, literal: &[Span]) -> (Option<Span>, Vec<Span>) {
    let inner = |at: usize| literal.iter().any(|&(start, end)| start < at && at < end);
    let mut runs: Vec<(usize, usize, usize)> = Vec::new();
    let mut run: Option<(usize, usize, usize)> = None;
    let (mut best, mut most) = (None, 0);
    for (at, word) in said.turn.tokens.iter().enumerate() {
        if !inner(at) && (said.turn.clauses.contains(&at) || joins(word)) {
            runs.extend(run.take());
            if joins(word) {
                continue;
            }
        }
        if said.folds[at].as_ref().is_some_and(|term| name.contains(term)) {
            let (start, _, count) = run.unwrap_or((at, at, 0));
            run = Some((start, at + 1, count + 1));
            if count + 1 > most {
                (best, most) = (Some((start, at + 1)), count + 1);
            }
        } else if !(rules.stopwords.contains(word) && run.is_some()) {
            runs.extend(run.take());
        }
    }
    runs.extend(run);
    (best, runs.into_iter().filter(|(_, _, count)| *count >= most.min(2)).map(|(start, end, _)| (start, end)).collect())
}

/// `_literal_separator_spans`: where the turn spells a name that itself holds punctuation or "and".
fn literal(turn: &Turn, row: &Anchor, short: Option<&String>) -> Vec<Span> {
    let mut found = BTreeSet::new();
    if turn.clauses.is_empty() && !turn.tokens.iter().any(|word| joins(word)) {
        return Vec::new();
    }
    for spelling in [&row.title].into_iter().chain(&row.aliases).chain(short) {
        let name = name(spelling);
        let words = tokens(&name);
        if words.is_empty() || !(words.iter().any(|word| joins(word)) || breaking(&name)) {
            continue;
        }
        let mut from = 0;
        while let Some(at) = turn.text[from..].find(&name).map(|at| from + at) {
            let before = tokens(&turn.text[..at]);
            let after = tokens(&turn.text[at + name.len()..]);
            if before.iter().chain(&words).chain(&after).eq(&turn.tokens) {
                found.insert((before.len(), before.len() + words.len()));
            }
            from = at + turn.text[at..].chars().next().map_or(1, char::len_utf8);
        }
    }
    found.into_iter().collect()
}

/// A clause of the turn that speaks of a property of one owner, by the places of its tokens.
pub struct Scope {
    pub start: usize,
    /// Where the property starts, after the owner.
    pub after: usize,
    pub end: usize,
}

impl Scope {
    /// Whether words said together at these two places touch the clause.
    pub fn holds(&self, (left, right): (usize, usize)) -> bool {
        self.start <= right && left < self.end
    }
}

/// `possessive_scopes`: the parts of the turn that speak of something's property.
pub fn scopes(turn: &Turn, language: &Language) -> Vec<Scope> {
    let words = &turn.tokens;
    let mut bounds: BTreeSet<usize> = turn.clauses.clone();
    bounds.extend([0, words.len()]);
    bounds.extend((0..words.len()).filter(|&at| joins(&words[at])));
    let bounds: Vec<usize> = bounds.into_iter().collect();
    let owns = |word: &str| unpossessed(word) != word && !language.stopword(unpossessed(word));
    bounds
        .windows(2)
        .filter_map(|bound| {
            let mut owners = (bound[0]..bound[1]).filter(|&at| owns(&words[at]));
            let after = owners.next().filter(|_| owners.next().is_none())? + 1;
            let next = words.get(after).filter(|_| after < bound[1])?;
            (!language.stopword(next) && !next.ends_with("ing") && !next.ends_with("ed"))
                .then_some(Scope { start: bound[0], after, end: bound[1] })
        })
        .collect()
}

impl Resolution<'_> {
    /// Whether every resolved anchor stands on the vector alone (`band_yieldable_paths`).
    pub fn yields(&self) -> bool {
        let mut resolved = self.anchors.iter().filter(|anchor| anchor.status == Status::Resolved).peekable();
        self.status == "resolved" && resolved.peek().is_some() && resolved.all(Candidate::yields)
    }
}

/// `demote_scoped_bands`.
fn demote_scoped(anchors: &mut [Candidate], scopes: &[Scope]) {
    for item in anchors {
        let owner = |&(start, end): &Span| scopes.iter().any(|scope| start < scope.after && scope.after <= end);
        if item.status == Status::Resolved
            && item.yields()
            && item.segment == "turn"
            && !item.spans.is_empty()
            && item.spans.iter().all(owner)
        {
            item.status = Status::Partial;
        }
    }
}

/// `_demote_subsumed_same_kind_aliases`: a name that stands only inside a longer one of the same kind.
fn demote_subsumed(anchors: &mut [Candidate], words: &[String]) {
    let split = |phrase: &String| phrase.split(' ').map(str::to_owned).collect::<Vec<String>>();
    let named: Vec<(String, Vec<Vec<String>>)> = anchors
        .iter()
        .filter(|item| item.status == Status::Resolved && !item.phrases.is_empty())
        .map(|item| (item.row.kind.clone(), item.phrases.iter().map(split).collect()))
        .collect();
    let longest = |phrases: &[Vec<String>]| phrases.iter().map(Vec::len).max().unwrap_or(0);
    for item in anchors.iter_mut().filter(|item| item.status == Status::Resolved && !item.phrases.is_empty()) {
        if item.status_without(Evidence::EXACT_ALIAS) == Some(Status::Resolved) {
            continue;
        }
        let own: Vec<Vec<String>> = item.phrases.iter().map(split).collect();
        let subsumed = named.iter().filter(|(kind, _)| *kind == item.row.kind).any(|(_, longer)| {
            let inside = |phrase: &Vec<String>| {
                longer.iter().any(|long| long.len() > phrase.len() && !places(long, phrase).is_empty())
            };
            let wide: Vec<Span> = longer.iter().flat_map(|long| places(words, long)).collect();
            let free = || {
                own.iter()
                    .flat_map(|phrase| places(words, phrase))
                    .any(|(start, end)| !wide.iter().any(|&(from, to)| from <= start && end <= to))
            };
            longest(longer) > longest(&own) && own.iter().all(inside) && !free()
        });
        if subsumed {
            item.status = Status::Partial;
        }
    }
}

/// `_narrowed_by_qualifier`: of anchors of a kind, those that the turn names with more words.
fn narrowed(anchors: Vec<Candidate>) -> Vec<Candidate> {
    let resolved: Vec<&Candidate> =
        anchors.iter().filter(|item| item.status == Status::Resolved && item.span.is_some()).collect();
    let mut dropped: HashMap<&str, HashSet<&str>> = HashMap::new();
    let mut chosen: HashMap<&str, Vec<&Candidate>> = HashMap::new();
    for item in resolved.iter().filter(|item| !item.evidence.has(Evidence::ALONE)) {
        let kind = item.row.kind.as_str();
        let wider: Vec<&Candidate> =
            resolved.iter().copied().filter(|other| other.row.kind == kind && item.inside(other)).collect();
        if !wider.is_empty() {
            chosen.entry(kind).or_default().extend(wider);
            dropped.entry(kind).or_default().insert(&item.row.id);
        }
    }
    let weak = Evidence::CONTACT.without(Evidence::RARE_TERM).without(Evidence::LEXICAL_OVERLAP);
    let kept: Vec<bool> = anchors
        .iter()
        .map(|item| {
            let kind = item.row.kind.as_str();
            let Some(ids) = dropped.get(kind) else { return true };
            !(ids.contains(item.row.id.as_str())
                || (item.status == Status::Partial
                    && !item.evidence.has(weak)
                    && chosen[kind].iter().any(|wide| item.inside(wide))))
        })
        .collect();
    let mut kept = kept.into_iter();
    anchors.into_iter().filter(|_| kept.next().unwrap_or(true)).collect()
}

/// `_competing_groups`: by kind, the anchors that no link joins, where the turn may mean one or another.
fn competing<'c, 'a>(resolved: &[&'c Candidate<'a>]) -> BTreeMap<String, Vec<&'c Candidate<'a>>> {
    let kinds: BTreeSet<&str> = resolved.iter().map(|item| item.row.kind.as_str()).collect();
    let mut groups = BTreeMap::new();
    for kind in kinds {
        let group = apart(resolved.iter().copied().filter(|item| item.row.kind == kind).collect());
        if group.len() < 2 {
            continue;
        }
        let blank = group.iter().any(|item| item.row.anchor_neighbourhood.contains(""));
        let own = |item: &Candidate| (blank || !item.row.path.is_empty()).then(|| item.row.path.clone());
        let mut members: HashMap<String, Vec<usize>> = HashMap::new();
        for (at, item) in group.iter().enumerate() {
            let pages: BTreeSet<String> = item.row.anchor_neighbourhood.iter().cloned().chain(own(item)).collect();
            for path in pages {
                members.entry(path).or_default().push(at);
            }
        }
        let mut reached: HashSet<usize> = [0].into();
        let mut pending = vec![0];
        while let Some(at) = pending.pop() {
            let row = group[at].row;
            for path in row.anchor_neighbourhood.iter().chain([&row.path]) {
                pending.extend(members.remove(path).into_iter().flatten().filter(|at| reached.insert(*at)));
            }
        }
        if reached.len() != group.len() {
            groups.insert(kind.to_owned(), group);
        }
    }
    groups
}

/// `_without_named_apart`: without those that the turn names each by words of its own.
fn apart<'c, 'a>(group: Vec<&'c Candidate<'a>>) -> Vec<&'c Candidate<'a>> {
    let mut counts: HashMap<&str, usize> = HashMap::new();
    for word in group.iter().flat_map(|item| &item.spelled) {
        *counts.entry(word).or_default() += 1;
    }
    if group.iter().any(|item| item.spelled.is_empty()) {
        return group;
    }
    group.into_iter().filter(|item| item.spelled.iter().any(|word| counts[word.as_str()] != 1)).collect()
}

/// `_ambiguity_dicts`: one entry for each thing that the group may mean.
fn told(kind: &str, group: &[&Candidate]) -> Vec<Sense> {
    let mut senses: Vec<(String, Vec<&str>)> = Vec::new();
    for item in group {
        match senses.iter_mut().find(|(reference, _)| reference == item.reference()) {
            Some((_, titles)) if !titles.contains(&item.row.title.as_str()) => titles.push(&item.row.title),
            Some(_) => {}
            None => senses.push((item.reference().to_owned(), vec![&item.row.title])),
        }
    }
    let sense = |(reference, titles): (String, Vec<&str>)| Sense {
        reference,
        title: titles.join("; "),
        kind: kind.to_owned(),
    };
    senses.into_iter().map(sense).collect()
}

/// `_bare_name_groups`: anchors that share the one word by which the turn speaks of somebody.
fn bare(anchors: &[Candidate], rules: &Rules) -> Result<Vec<Sense>, Reason> {
    let mut names: BTreeMap<(&str, &str), Vec<&Candidate>> = BTreeMap::new();
    for item in anchors {
        if item.status == Status::Partial
            && rules.bare_name_kinds.contains(&item.row.kind)
            && item.contact.len() == 1
            && item.evidence.of(Evidence::CONTACT) == Evidence::RARE_TERM
        {
            names.entry((&item.row.kind, item.contact.first().unwrap())).or_default().push(item);
        }
    }
    let mut senses = Vec::new();
    for ((_, word), members) in names {
        let mut people = true;
        for item in &members {
            people &= rules.persons.contains(&registry_token(&item.row.entity_type)?);
        }
        let spoken = if people {
            !members.iter().any(|item| item.lower_case)
        } else {
            cased_word(word) && members.iter().any(|item| item.capitalised)
        };
        if members.len() >= 2 && spoken {
            for (kind, group) in competing(&members) {
                senses.extend(told(&kind, &group));
            }
        }
    }
    Ok(senses)
}
