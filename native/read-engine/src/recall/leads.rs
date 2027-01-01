//! What a turn reaches: the anchors that it names, else the pages that its words do (`working_set.compile_packet`
//! for the turn slice, and `context_views.turn_leads` over its packet).

use std::cell::OnceCell;
use std::collections::{BTreeMap, BTreeSet, HashSet};
use std::sync::Arc;

use rusqlite::{Connection, OptionalExtension};
use serde::Deserialize;

use crate::encoder::Encoder;
use crate::fold;
use crate::protocol::Reason;
use crate::read::Reader;
use crate::resident::matrix::{exact, product, Matrix, ROUNDING};
use crate::resident::proof::Sidecar;
use crate::search::pages::Pages;
use crate::search::query::space;
use crate::search::ties::NEAR;
use crate::shown;
use crate::store::Control;

use super::anchors::{Anchor, Anchors};
use super::band::{self, Scores};
use super::conversation::{self, Conversation, Heard, Origins, TURN};
use super::reach::{self, Contacts, Hits, Reach, Uncarried};
use super::resolve::{self, candidates, places, resolve, says_title, scopes, Evidence, Lanes, Names, Status};
use super::slice::{Leads, Match};
use super::tokens::{name, tokens_again, tokens_of};
use super::trail::Trail;
use super::turn::{Language, Turn};
use super::work::{ClaimWords, Claims};

/// The kind of an anchor whose path names its collection and not itself.
const PLAN: &str = "plan";

/// The words of a name that the turn says only in part, with the pages of the anchors that have it.
type Halves = BTreeMap<BTreeSet<String>, BTreeSet<String>>;

/// `read_engine_recall_state._leads`.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    resolution: resolve::Rules,
    reach: reach::Rules,
    /// Whether the worker ranks over the pages that it admits: a collection may withhold one. Else the text index ranks.
    pub ranks_admitted: bool,
    band: band::Rules,
    claims: ClaimWords,
    /// The pages that are used much, by the key of the usage log (`usage.canon`).
    used: HashSet<String>,
    /// The folder that a key leaves out, with its end.
    root_prefix: String,
}

impl Rules {
    pub fn resolution(&self) -> &resolve::Rules {
        &self.resolution
    }

    pub fn band(&self) -> &band::Rules {
        &self.band
    }

    pub fn reach(&self) -> &reach::Rules {
        &self.reach
    }

    pub fn claims(&self) -> &ClaimWords {
        &self.claims
    }
}

/// What the turn means beside its words. Every part of a recall that compares the turn reads it here, so the turn is
/// encoded once, and scored against the pages once.
pub struct Meaning<'a> {
    encoder: Arc<Encoder>,
    pub matrix: Arc<Matrix>,
    sidecar: &'a Connection,
    /// What the sidecar says of its vectors.
    named: &'a Sidecar,
    turn: &'a str,
    /// How many tokens of the turn its vector reads.
    tokens: usize,
    vector: OnceCell<Vec<f32>>,
    scores: OnceCell<Vec<f32>>,
}

impl<'a> Meaning<'a> {
    /// `turn` is the turn as the person wrote it.
    pub fn new(
        encoder: Arc<Encoder>,
        matrix: Arc<Matrix>,
        sidecar: &'a Connection,
        named: &'a Sidecar,
        turn: &'a str,
        rules: &'a Rules,
    ) -> Meaning<'a> {
        let (vector, scores) = (OnceCell::new(), OnceCell::new());
        Meaning { encoder, matrix, sidecar, named, turn, tokens: rules.band.turn_tokens, vector, scores }
    }

    /// The same reading of another text than the turn.
    pub fn of(&self, text: &'a str) -> Meaning<'a> {
        Meaning {
            encoder: self.encoder.clone(),
            matrix: self.matrix.clone(),
            turn: text,
            vector: OnceCell::new(),
            scores: OnceCell::new(),
            ..*self
        }
    }

    /// The turn's vector.
    pub fn vector(&self) -> Result<&[f32], Reason> {
        if let Some(vector) = self.vector.get() {
            return Ok(vector);
        }
        let vector = self.encoder.turn(self.turn, self.tokens).map_err(|_| Reason::VectorLane)?;
        Ok(self.vector.get_or_init(|| vector))
    }

    /// The score of each row of the matrix, each of which may be off by `ROUNDING`.
    pub fn scores(&self) -> Result<&[f32], Reason> {
        let vector = self.vector()?;
        Ok(self.scores.get_or_init(|| self.matrix.scores(vector)))
    }

    /// Whether a part has read the turn's vector already (`working_set_runtime.remembered_turn_vector`).
    pub fn encoded(&self) -> bool {
        self.vector.get().is_some()
    }

    /// The pages whose rows the store does not vouch for now. A profile is not selected by such rows, and leads are.
    pub fn withheld(&self, reader: &Reader) -> Result<HashSet<String>, Reason> {
        self.named.withheld(reader.conn, self.sidecar, reader.control)
    }

    /// The best score of a page's rows, None for a page without vectors (`PageScorer.best_scores`).
    pub fn best(&self, path: &str, control: &Control) -> Result<Option<f32>, Reason> {
        let scores = self.scores()?;
        let places = self.matrix.places(path);
        let Some(most) = scores[places.clone()].iter().copied().max_by(f32::total_cmp) else { return Ok(None) };
        let near = places.filter(|at| scores[*at] >= most - 2.0 * ROUNDING).map(|at| self.matrix.row(at, 0.0)).collect();
        Ok(exact(self.sidecar, self.vector()?, near, control)?.first().map(|row| row.score))
    }

    /// The score of one row, read from the vectors themselves.
    pub fn exact(&self, at: usize, control: &Control) -> Result<f32, Reason> {
        let row = exact(self.sidecar, self.vector()?, vec![self.matrix.row(at, 0.0)], control)?;
        row.first().map(|row| row.score).ok_or(Reason::StoreError)
    }

}

/// What the leads are read from. All of it is one state of the vault.
pub struct Basis<'a> {
    pub reader: &'a Reader<'a>,
    pub pages: &'a Pages<'a>,
    pub anchors: &'a Anchors,
    /// The file that holds the anchors and the vectors of their words.
    pub activation: &'a Connection,
    pub names: &'a Names,
    /// The words of the pages that the worker admits, where it ranks by them.
    pub words: Option<reach::Words<'a>>,
    pub language: &'a Language,
    pub rules: &'a Rules,
    /// What the vault's collections claim.
    pub claims: &'a Claims,
    /// None when the worker ranks without vectors.
    pub meaning: Option<&'a Meaning<'a>>,
    pub conversation: &'a Conversation,
    /// The pages that changed since the anchors were read, if any did.
    pub trail: Option<&'a Trail>,
    /// Whether the focus takes the turn's place (`trigger=task_refresh`).
    pub refresh: bool,
}

impl Basis<'_> {
    /// The leads of a turn that says something. `written` is the turn as the person wrote it.
    pub fn leads(&self, written: &str, turn: &Turn) -> Result<Leads, Reason> {
        let (near, semantic) = self.near()?;
        let subject = self.language.subject(written);
        let owners = scopes(turn, self.language);
        let reach = Reach::new(self.reader, self.pages, self.language, &self.rules.reach, &subject, &owners).over(self.words);
        let paths: BTreeSet<String> =
            self.anchors.rows.iter().map(|row| row.path.clone()).filter(|path| !path.is_empty()).collect();
        let found: HashSet<String> = reach.anchors(&paths)?.into_iter().collect();
        let mut without = |paths: &BTreeSet<String>, words: &BTreeSet<String>| reach.without(paths, words);
        let claimed = self.claimed(turn);
        let lanes = Lanes { near, found, used: self.used()?, claimed, without: &mut without };
        let reached = candidates(turn, self.anchors, self.names, self.language, &self.rules.resolution, lanes)?;
        // The names were asked before (`Trail::unnamed`). This is for the anchors that a vector or a page's text found.
        reached.iter().try_for_each(|item| self.unmoved(item.row))?;
        let mut halves = Halves::new();
        for item in reached.iter().filter(|item| !item.partial.is_empty() && !item.row.path.is_empty()) {
            halves.entry(item.partial.clone()).or_default().insert(item.row.path.clone());
        }
        let mut leads = Leads {
            leads: Vec::new(),
            evidence: vec![("lexical_evidence", "available".to_owned()), ("semantic_evidence", semantic.to_owned())],
            intent: None,
            cut: false,
        };
        let focus = self.conversation.focus(self.language)?;
        if !self.refresh {
            let heard = self.conversation.heard(self, Some(turn), focus.as_ref(), reached)?;
            return self.reached(turn, &reach, heard, &halves, leads);
        }
        if let Some(trail) = self.trail {
            reached.iter().try_for_each(|item| trail.linked(item.row))?;
        }
        // The turn only says how its own words resolve. What the agent looks for is the focus alone.
        let resolution = resolve(reached, &turn.tokens, turn, self.language, &self.rules.resolution)?;
        leads.intent = Some(resolution.status);
        let Some(focus) = &focus else { return Ok(leads) };
        let subject = self.language.subject(&self.conversation.focus);
        let owners = scopes(focus, self.language);
        let reach = Reach::new(self.reader, self.pages, self.language, &self.rules.reach, &subject, &owners).over(self.words);
        let heard = self.conversation.heard(self, None, Some(focus), Vec::new())?;
        self.reached(focus, &reach, heard, &BTreeMap::new(), leads)
    }

    /// Refuse an anchor whose page changed since the index read it.
    fn unmoved(&self, row: &Anchor) -> Result<(), Reason> {
        self.trail.map_or(Ok(()), |trail| trail.unmoved(&row.path))
    }

    /// The collection whose claims a text covers, by its manifest's path (`_claims_winner`).
    pub fn claimed(&self, said: &Turn) -> Option<&str> {
        self.claims.route(&self.rules.claims, &said.tokens)
    }

    /// The leads of a turn, or of the focus that stands for it, from the anchors that it reaches.
    fn reached(
        &self,
        turn: &Turn,
        reach: &Reach,
        heard: Heard,
        halves: &Halves,
        mut leads: Leads,
    ) -> Result<Leads, Reason> {
        let Heard { reached, origins, words, earlier } = heard;
        let resolution = resolve(reached, &words, turn, self.language, &self.rules.resolution)?;
        let senses: HashSet<&str> = resolution.senses.iter().map(|sense| sense.reference.as_str()).collect();
        let mut carried_nothing = false;
        // The pages that the words which name no anchor name beside those that the turn reached.
        let mut beside = Vec::new();
        let mut uncarried = Vec::new();
        let mut contacts = Contacts::new();
        if resolution.status == "resolved" && !turn.referential {
            // Where the vector alone drew the pages in, one other page that the words name may take their place. It does
            // when the turn finds a unit on it, and which units those are is not ported.
            if resolution.yields() {
                let named = reach.uncarried(&reach.groups("", &mut Contacts::new())?, &HashSet::new()).pages;
                let drawn = |path: &str| resolution.anchors.iter().any(|item| item.status == Status::Resolved && item.row.path == path);
                if let [path] = &named[..] {
                    if !drawn(path) && self.may_lead(turn, reach, path, None, &[])? {
                        return Err(Reason::NotPorted);
                    }
                }
            }
            let named = self.beside(&resolution, reach, &mut contacts)?;
            (beside, uncarried) = (named.0, named.1.pages);
            leads.cut = named.1.cut;
        } else if resolution.status == "unresolved" {
            // What the turn points back at comes before the pages that its words find.
            let silent = !resolution.anchors.iter().any(|anchor| anchor.evidence.has(Evidence::WORDED));
            if silent && turn.points_back && turn.local.is_empty() {
                let (one, meant) = conversation::carried(self, turn, earlier)?;
                let (matched, evidence) =
                    if one { (Match::Partial, Evidence::CONVERSATION) } else { (Match::Ambiguous, Evidence::default()) };
                let most = if one { 1 } else { self.rules.resolution.most_choices };
                for item in meant.iter().take(most) {
                    leads.add(item.reference(), matched, evidence, conversation::EARLIER);
                }
                if !meant.is_empty() {
                    return Ok(leads);
                }
            }
            // The map slice has neither attribution nor continuity refs, so heat supplies no referent.
            // A cue can still reach the conversation above, but never names a page by retrieval.
            if turn.referential {
                list(&resolution, &senses, &origins, &mut leads);
                senses_of(&resolution, &origins, &mut leads);
                return Ok(leads);
            }
            let groups = reach.groups("", &mut contacts)?;
            let domains = reach.domains(&groups, &HashSet::new());
            let named = reach.uncarried(&groups, &domains.iter().map(|(path, _)| path.as_str()).collect());
            leads.cut = named.cut;
            if !domains.is_empty() {
                self.carried(turn, reach, halves, domains, &contacts, &origins, &mut leads)?;
                self.none_named_in(&leads)?;
                // Where none of the pages may lead, the anchors stand as candidates, and no other page is listed.
                if leads.leads.is_empty() {
                    list(&resolution, &HashSet::new(), &origins, &mut leads);
                }
                for path in &named.pages {
                    leads.add(path, Match::Named, Evidence::RETRIEVAL, origins.of(path, ""));
                }
                return Ok(leads);
            }
            if !named.pages.is_empty() {
                // `_named_anchors` stand for the anchors here.
                for path in named.pages {
                    let matched = if senses.contains(path.as_str()) { Match::Ambiguous } else { Match::Named };
                    leads.add(&path, matched, Evidence::RETRIEVAL, origins.of(&path, ""));
                }
                senses_of(&resolution, &origins, &mut leads);
                return Ok(leads);
            }
            carried_nothing = groups.is_empty();
        }
        let listed = list(&resolution, &senses, &origins, &mut leads);
        if resolution.status != "resolved" && carried_nothing {
            let titled = reach.listing()?;
            let mut named: Vec<&String> =
                titled.named.iter().map(|(path, _)| path).filter(|path| !listed.contains(path.as_str())).collect();
            leads.cut = named.len() > reach.most_named() || titled.more;
            named.truncate(reach.most_named());
            for path in &named {
                let matched = if senses.contains(path.as_str()) { Match::Ambiguous } else { Match::Named };
                leads.add(path, matched, Evidence::LEXICAL_OVERLAP.and(Evidence::RETRIEVAL), origins.of(path, ""));
            }
            senses_of(&resolution, &origins, &mut leads);
            if resolution.anchors.is_empty() && named.is_empty() && !turn.content.is_empty() {
                let (related, cut) = self.related(&titled.window, reach)?;
                leads.cut |= cut;
                for path in related {
                    leads.add(&path, Match::Related, Evidence::RETRIEVAL.and(Evidence::VECTOR_BAND), TURN);
                }
            }
            return Ok(leads);
        }
        self.carried(turn, reach, halves, beside, &contacts, &origins, &mut leads)?;
        for path in &uncarried {
            let matched = if senses.contains(path.as_str()) { Match::Ambiguous } else { Match::Named };
            leads.add(path, matched, Evidence::RETRIEVAL, origins.of(path, ""));
        }
        senses_of(&resolution, &origins, &mut leads);
        Ok(leads)
    }

    /// `_carried_material`: the pages that a phrase of the turn names alone. One whose title the turn says is reached as
    /// an anchor would be.
    fn carried(
        &self,
        turn: &Turn,
        reach: &Reach,
        halves: &Halves,
        mut pages: Hits,
        contacts: &Contacts,
        origins: &Origins,
        leads: &mut Leads,
    ) -> Result<(), Reason> {
        for (words, owners) in halves {
            // A page that is an anchor too, and that the turn names in part, must be found without that part of its name.
            let affected: BTreeSet<String> =
                pages.iter().map(|(path, _)| path).filter(|path| owners.contains(*path)).cloned().collect();
            if !affected.is_empty() {
                let still = reach.without(&affected, words)?;
                pages.retain(|(path, _)| !affected.contains(path) || still.contains(path));
            }
        }
        for (path, _) in &pages {
            if !self.may_lead(turn, reach, path, contacts.get(path), &pages)? {
                continue;
            }
            let mut indexed = self.anchors.rows.iter().rev().filter(|row| row.path == *path && row.kind != PLAN);
            let title = match indexed.next().map(|row| &row.title).filter(|title| !title.is_empty()) {
                Some(title) => title.clone(),
                None => reach.title(path)?,
            };
            let said = !title.is_empty() && says_title(turn, &title, self.language, &self.rules.resolution);
            let (matched, evidence) = match said {
                true => (Match::Resolved, Evidence::LEXICAL_OVERLAP.and(Evidence::RETRIEVAL)),
                false => (Match::Carried, Evidence::RETRIEVAL),
            };
            leads.add(path, matched, evidence, origins.of(path, ""));
        }
        Ok(())
    }

    /// `_carry_admission`: a page that only the words of an owner's clause found leads with a unit that holds the owner
    /// and the property together, and with nothing else.
    fn may_lead(
        &self,
        turn: &Turn,
        reach: &Reach,
        path: &str,
        found: Option<&BTreeSet<(usize, usize)>>,
        pages: &[(String, f64)],
    ) -> Result<bool, Reason> {
        if reach.scopes.is_empty() {
            return Ok(true);
        }
        let whole = |(start, end): (usize, usize)| turn.clauses.range(start + 1..end).next().is_none();
        let mut names = vec![self.pages.page(path)?.title.clone()];
        names.extend(self.pages.aliases(path)?);
        if names.iter().any(|written| places(&turn.tokens, &tokens_again(&name(written))).into_iter().any(whole)) {
            return Ok(true);
        }
        let Some(found) = found.filter(|found| !found.is_empty()) else { return Ok(false) };
        if !found.iter().all(|at| reach.scopes.iter().any(|scope| scope.holds(*at))) {
            return Ok(true);
        }
        let units: bool = self
            .reader
            .conn
            .prepare_cached("SELECT EXISTS (SELECT 1 FROM semantic_units WHERE parent_path = ? AND form = 'rich')")
            .and_then(|mut statement| statement.query_row([path], |row| row.get(0)))
            .map_err(self.reader.fail(Reason::StoreError))?;
        if !units {
            return Ok(false);
        }
        // A relation cannot prove the subject unless a name ends at the possessive in a clause that found this page.
        // Python looks among index anchors and the titles of this batch alone, never the whole catalogue.
        let owner = |written: &str| {
            places(&turn.tokens, &tokens_again(&name(written))).into_iter().filter(|&span| whole(span)).any(|(_, end)| {
                reach.scopes.iter().any(|scope| scope.after == end && found.iter().any(|at| scope.holds(*at)))
            })
        };
        // A possible owner still needs the worker's relation and category registries.
        for row in self.anchors.rows.iter().filter(|row| !row.path.is_empty()) {
            if owner(&row.title) || row.aliases.iter().any(|alias| owner(alias)) {
                return Err(Reason::NotPorted);
            }
        }
        for (other, _) in pages {
            if owner(&self.pages.page(other)?.title) {
                return Err(Reason::NotPorted);
            }
        }
        Ok(false)
    }

    /// `_carried_links` sees only served unit text. Page pointers carry no text and context is never part of a mention.
    fn none_named_in(&self, leads: &Leads) -> Result<(), Reason> {
        let fail = self.reader.fail(Reason::StoreError);
        let pages: Vec<&str> = leads.leads.iter().map(|lead| lead.reference.as_str()).collect();
        for page in &pages {
            let linked = self.anchors.rows.iter().enumerate().filter(|(_, row)| {
                !row.path.is_empty() && !pages.contains(&row.path.as_str()) && row.links.iter().any(|(other, _, _)| other == page)
            });
            let mut names: Vec<Vec<String>> = Vec::new();
            for (at, row) in linked {
                self.unmoved(row)?;
                for name in [&row.title].into_iter().chain(&row.aliases).chain(self.names.short(at)) {
                    names.push(tokens_of(name)?);
                }
            }
            if names.is_empty() {
                continue;
            }
            // Refuse stale derivations before using the absence of a mention. Python serves whole units, so
            // `_first_mention` compares token windows even in scripts without spaces, never embedded names.
            self.pages.page(page)?;
            let mut statement = self
                .reader
                .conn
                .prepare_cached("SELECT content FROM semantic_units WHERE parent_path = ?")
                .map_err(&fail)?;
            let mut rows = statement.query([page]).map_err(&fail)?;
            while let Some(row) = rows.next().map_err(&fail)? {
                let text = tokens_of(&row.get::<_, String>(0).map_err(&fail)?)?;
                if names.iter().any(|name| !places(&text, name).is_empty()) {
                    return Err(Reason::NotPorted);
                }
            }
        }
        Ok(())
    }

    /// The anchors' pages that are used much, by the key of `usage.canon`.
    fn used(&self) -> Result<HashSet<String>, Reason> {
        let mut used = HashSet::new();
        for row in self.anchors.rows.iter().filter(|_| !self.rules.used.is_empty()) {
            let path = row.path.trim_matches(space).replace('\\', "/");
            let path = shown::without_suffix(&path);
            let key = path.strip_prefix(&self.rules.root_prefix).unwrap_or(path);
            if !key.is_empty() && self.rules.used.contains(&fold::lower(key).ok_or(Reason::PageUnported)?) {
                used.insert(row.path.clone());
            }
        }
        Ok(used)
    }

    /// `_named_beside`: the pages that the words which name no resolved anchor name, carried and only listed.
    fn beside(
        &self,
        resolution: &resolve::Resolution,
        reach: &Reach,
        contacts: &mut Contacts,
    ) -> Result<(Hits, Uncarried), Reason> {
        let mut consumed: BTreeSet<&str> = BTreeSet::new();
        let mut exclude: HashSet<&str> = HashSet::new();
        for anchor in resolution.anchors.iter().filter(|anchor| anchor.status == Status::Resolved) {
            consumed.extend(anchor.consumed());
            exclude.extend(anchor.row.neighbourhood.iter().map(String::as_str));
            exclude.insert(&anchor.row.path);
        }
        let consumed: Vec<&str> = consumed.into_iter().collect();
        let groups = reach.groups(&consumed.join(" "), contacts)?;
        let carried = reach.domains(&groups, &exclude);
        exclude.extend(carried.iter().map(|(path, _)| path.as_str()));
        exclude.extend(resolution.anchors.iter().map(|anchor| anchor.row.path.as_str()).filter(|path| !path.is_empty()));
        let uncarried = reach.uncarried(&groups, &exclude);
        Ok((carried, uncarried))
    }

    /// `signature_evidence`: the anchors whose own words lie nearer to the turn than chance brings them.
    fn near(&self) -> Result<(HashSet<String>, &'static str), Reason> {
        let none = HashSet::new;
        let Some(meaning) = self.meaning else {
            return Ok((none(), "disabled"));
        };
        let fail = self.reader.fail(Reason::StoreError);
        let stored: Option<String> = self
            .activation
            .prepare_cached("SELECT value FROM index_meta WHERE key = 'activation_encoder_fingerprint'")
            .and_then(|mut statement| statement.query_row([], |row| row.get(0)).optional())
            .map_err(&fail)?;
        if stored.as_deref() != Some(meaning.named.fingerprint()) {
            return Ok((none(), "absent"));
        }
        // Too few anchors say nothing about chance, and the worker does not encode the turn for them.
        let least = self.rules.band.least_rows.max(1) as i64;
        let held: i64 = self
            .activation
            .prepare_cached("SELECT count(*) FROM (SELECT 1 FROM anchor_vectors LIMIT ?)")
            .and_then(|mut statement| statement.query_row([least], |row| row.get(0)))
            .map_err(&fail)?;
        if held == 0 {
            return Ok((none(), "absent"));
        }
        if held < least {
            return Ok((none(), "uncalibrated"));
        }
        let mut statement = self
            .activation
            .prepare_cached("SELECT anchor_id, vector FROM anchor_vectors ORDER BY anchor_id")
            .map_err(&fail)?;
        let mut rows = statement.query([]).map_err(&fail)?;
        let (mut ids, mut scores) = (Vec::new(), Vec::new());
        while let Some(row) = rows.next().map_err(&fail)? {
            let bytes = row.get_ref(1).and_then(|value| Ok(value.as_blob()?)).map_err(&fail)?;
            // Python keeps the rows as wide as the first one and compares nothing when the turn's is not.
            let score = product(bytes, meaning.vector()?).ok_or(Reason::VectorLane)?;
            let length = length(bytes).max(1e-12);
            ids.push(row.get::<_, String>(0).map_err(&fail)?);
            scores.push((f64::from(score) / length) as f32);
        }
        let mut scores = Scores { rough: &scores, loose: 0.0, exact: &mut |at| Ok(scores[at]) };
        Ok(match self.rules.band.cleared(&mut scores)? {
            None => (none(), "uncalibrated"),
            Some(cleared) if cleared.len() > self.rules.band.most_anchors => (none(), "ready"),
            Some(cleared) => (cleared.into_iter().map(|(at, _)| ids[at].clone()).collect(), "ready"),
        })
    }

    /// `related_pages`: the pages of the window whose text lies nearer to the turn than chance brings a row, and whether
    /// some are left out.
    fn related(&self, window: &[(String, f64)], reach: &Reach) -> Result<(Vec<String>, bool), Reason> {
        // The worker reads the pages with the vector that the anchors' reading made, and makes none for them.
        let Some(meaning) = self.meaning.filter(|meaning| meaning.encoded()) else {
            return Ok((Vec::new(), false));
        };
        if window.is_empty() {
            return Ok((Vec::new(), false));
        }
        let control = self.reader.control;
        let mut read = |at: usize| meaning.exact(at, control);
        let mut scores = Scores { rough: meaning.scores()?, loose: f64::from(ROUNDING), exact: &mut read };
        let Some(cleared) = self.rules.band.cleared(&mut scores)? else {
            return Ok((Vec::new(), false));
        };
        // Each page by its best row.
        let mut pages: BTreeMap<usize, f32> = BTreeMap::new();
        for (at, score) in cleared {
            let path = meaning.matrix.row(at, score).path;
            if let Some(rank) = window.iter().position(|(known, _)| **known == *path) {
                let best = pages.entry(rank).or_insert(score);
                *best = best.max(score);
            }
        }
        let mut best: Vec<(usize, f32)> = pages.into_iter().collect();
        best.sort_by(|one, other| other.1.total_cmp(&one.1).then(one.0.cmp(&other.0)));
        let mut listed: Vec<(usize, f32)> = Vec::new();
        for page in best {
            if listed.len() > reach.most_named() {
                break;
            }
            if reach.current(&window[page.0].0)? {
                listed.push(page);
            }
        }
        // Two pages that score alike can stand in either order, copies of one text too.
        if listed.windows(2).any(|pair| pair[0].1 - pair[1].1 <= 2.0 * NEAR) {
            return Err(Reason::VectorLane);
        }
        let cut = listed.len() > reach.most_named();
        listed.truncate(reach.most_named());
        Ok((listed.into_iter().map(|(rank, _)| window[rank].0.clone()).collect(), cut))
    }
}

/// `_listed_anchors`: a page that only a ranking reached is no lead. Returns the paths of the anchors that are.
fn list<'r>(
    resolution: &'r resolve::Resolution,
    senses: &HashSet<&str>,
    origins: &Origins,
    leads: &mut Leads,
) -> HashSet<&'r str> {
    let mut listed = HashSet::new();
    for anchor in &resolution.anchors {
        let matched = match anchor.status {
            Status::Partial if !anchor.evidence.has(Evidence::LISTED) => continue,
            _ if senses.contains(anchor.reference()) => Match::Ambiguous,
            Status::Resolved => Match::Resolved,
            Status::Partial => Match::Partial,
        };
        leads.add(anchor.reference(), matched, anchor.evidence, origins.of(anchor.reference(), &anchor.row.path));
        listed.insert(anchor.row.path.as_str());
    }
    listed
}

/// Each thing that a word of the turn may mean leads as a question.
fn senses_of(resolution: &resolve::Resolution, origins: &Origins, leads: &mut Leads) {
    for sense in &resolution.senses {
        leads.add(&sense.reference, Match::Ambiguous, Evidence::default(), origins.of(&sense.reference, ""));
    }
}

fn length(blob: &[u8]) -> f64 {
    let (values, _) = blob.as_chunks::<4>();
    values.iter().map(|value| f64::from(f32::from_le_bytes(*value)).powi(2)).sum::<f64>().sqrt()
}
