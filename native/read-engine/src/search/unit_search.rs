//! A search by words that ranks units alone (`find._find_semantic_units`). With the category and kind shortcuts it ranks
//! every unit of theirs (`unit_rank.rs`); for `result_level` "unit" without them the word index and the vectors propose
//! the units.

use std::collections::HashMap;
use std::path::Path;
use std::rc::Rc;
use std::sync::Arc;

use serde::Deserialize;
use serde_json::Value;

use crate::fold::{self, Unicode};
use crate::json::J;
use crate::protocol::{Reason, Record, Reply, Request, Status, Timings};
use crate::read::{self, Reader};
use crate::resident::Resident;
use crate::sha256::hex_digest;
use crate::store::{Window, STORE_FILE};

use super::unit_hit::{Found, Units};
use super::unit_rank::{self, Corpus, Pass, Standing, Vectors};
use super::{current, listing, pagination, paging, query, referents, unfiled, units, words, Moves, Pages, Ranked, State};

const UNPORTED: Reason = Reason::UnitSearchUnported;
/// The most words by which the word index ranks units: nothing stops SQLite while it compares them with each other.
const MOST_WORDS: usize = 32;

/// What a reply says when a lane failed, and when it could compare some units by their words alone.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Notices {
    /// `commands._SEARCH_NOTICE_DEGRADED`
    failed: String,
    /// `commands._SEARCH_NOTICE_WORDS_ONLY`
    words_only: String,
}

pub struct Asked {
    /// Neither a category nor a kind is asked for.
    plain: bool,
    text: String,
    stems: Vec<String>,
    /// The person or thing that the words ask for.
    cue: Option<referents::Cue>,
    /// The units that the search ranks: their categories and kinds, their scope and their pages' filters.
    list: listing::Asked,
    full: bool,
    rerank: Option<bool>,
    limit: i64,
}

pub fn arguments(args: &Value, state: &State) -> Result<Option<Asked>, Reason> {
    let options = args.get("options").and_then(Value::as_object);
    let at = |name| options.and_then(|options| options.get(name));
    let named = |name| at(name).filter(|value| !value.is_null() && !value.as_array().is_some_and(Vec::is_empty));
    let (categories, kinds) = (named("categories"), named("kinds"));
    let plain = categories.is_none() && kinds.is_none();
    if plain && at("result_level").and_then(Value::as_str) != Some("unit") {
        return Ok(None);
    }
    if !state.listing.valid() {
        return Err(UNPORTED);
    }
    let mut asked = Asked {
        plain,
        text: String::new(),
        stems: Vec::new(),
        cue: None,
        list: state.listing.proposing(categories, kinds).map_err(|_| UNPORTED)?,
        full: false,
        rerank: None,
        limit: state.default_limit,
    };
    for (name, value) in args.as_object().ok_or(UNPORTED)? {
        match (name.as_str(), value) {
            ("query", Value::String(text)) => asked.text.clone_from(text),
            ("limit", _) if !value.is_null() => asked.limit = value.as_i64().ok_or(UNPORTED)?,
            ("detail", Value::String(text)) if text == "full" && !plain => asked.full = true,
            ("detail", Value::String(text)) if text == "compact" => {}
            ("types" | "tags" | "projects", value) if !value.is_null() => {
                asked.list.filters.set(name, value).map_err(|_| UNPORTED)?
            }
            (
                "query" | "limit" | "detail" | "types" | "tags" | "projects" | "file_types" | "filters" | "deep"
                | "more" | "people",
                Value::Null,
            ) => {}
            ("filters", Value::Object(filters)) if filters.is_empty() => {}
            ("filters", value) => asked.list.filters.express(value).map_err(|_| UNPORTED)?,
            // `Paging::page` reads it.
            ("more", Value::String(_)) => {}
            ("deep", Value::Bool(false)) => {}
            ("options", _) => {}
            _ => return Err(UNPORTED),
        }
    }
    for (name, value) in options.into_iter().flatten() {
        match (name.as_str(), value) {
            ("categories" | "kinds" | "rerank", Value::Null) => {}
            ("categories" | "kinds", Value::Array(names)) => asked.list.filters.beside(names.len()).map_err(|_| UNPORTED)?,
            ("rerank", Value::Bool(value)) => asked.rerank = Some(*value),
            // A search that ranks by its words adds no category and says so.
            ("widen_categories", Value::Bool(widens)) => asked.list.note = widens.then(|| state.listing.ties.ranked.clone()),
            ("scope", Value::String(scope)) if scope == "vault" => asked.list.vault = true,
            ("scope", Value::String(scope)) if scope == "kb" => {}
            ("mode", Value::String(mode)) if mode == "hybrid" => {}
            ("result_level", Value::String(level)) if level == "auto" || level == "unit" => {}
            _ => return Err(UNPORTED),
        }
    }
    // Python answers the literal words (`keyword`) as a complete list with its total, and `listing.rs` answers a search
    // without words.
    if asked.text.trim_matches(query::space).is_empty()
        || asked.limit < 1
        || asked.limit > 100
        || !asked.text.is_ascii() && Unicode::named(&state.unicode).is_none()
        || asked.text.len() > 512
        || asked.text.contains('\0')
        // The units of no project that such a search leaves out are counted for the shortcuts alone.
        || plain && asked.list.filters.of_projects()
    {
        return Err(UNPORTED);
    }
    // The full form states the score by meaning, whose last digit can differ here.
    if state.embeddings && asked.full {
        return Err(Reason::VectorLane);
    }
    asked.cue = referents::Cue::of(&asked.text, &state.referents).map_err(|_| UNPORTED)?;
    asked.stems = words::units(&asked.text, true)
        .map_err(|_| UNPORTED)?
        .into_iter()
        .flat_map(|unit| unit.stems)
        .collect();
    if plain && asked.stems.len() > MOST_WORDS {
        return Err(UNPORTED);
    }
    Ok(Some(asked))
}

fn checkpoint(reader: &Reader) -> Result<(), Reason> {
    reader.control.stop_reason().map_or(Ok(()), Err)
}

/// Where a unit stands in its page's text, counted in code points.
#[derive(Deserialize)]
struct Occurrence {
    start_offset: usize,
    end_offset: usize,
    line: usize,
    end_line: usize,
    source_hash: String,
}

impl Occurrence {
    /// `source_span` of a hit, proven by the text that it names.
    fn span(&self, body: &str) -> Result<J, Reason> {
        let byte = |at| {
            body.char_indices()
                .map(|(byte, _)| byte)
                .chain([body.len()])
                .nth(at)
                .ok_or(UNPORTED)
        };
        let (start, end) = (byte(self.start_offset)?, byte(self.end_offset)?);
        if start >= end || hex_digest(&body.as_bytes()[start..end]) != self.source_hash {
            return Err(Reason::UnitsBehind);
        }
        let position = |at| {
            let prefix: &str = &body[..at];
            let line = prefix.bytes().filter(|c| *c == b'\n').count() + 1;
            let column = prefix.rsplit('\n').next().unwrap_or("").chars().count() + 1;
            (line, column)
        };
        let ((first, column), (last, end_column)) = (position(start), position(end));
        if (first, last) != (self.line, self.end_line) {
            return Err(Reason::UnitsBehind);
        }
        Ok(J::obj([
            ("start_line", J::Int(first as i64)),
            ("start_column", J::Int(column as i64)),
            ("end_line", J::Int(last as i64)),
            ("end_column", J::Int(end_column as i64)),
            ("start_offset", J::Int(self.start_offset as i64)),
            ("end_offset", J::Int(self.end_offset as i64)),
        ]))
    }
}

/// The hit of `detail: full` (`SemanticUnitHit.as_dict`), from its compact form.
fn detailed(reader: &Reader, pages: &Pages, hit: J, found: &Found, signals: &J) -> Result<J, Reason> {
    let (unit, path) = (found.unit(), &found.key.parent_path);
    let page = pages.page(path)?;
    let stored = pages.stored(path, &page)?;
    type Columns = (String, String, String, Option<String>, String);
    let (raw, key, tags, context, structure): Columns = reader
        .conn
        .prepare_cached(
            "SELECT u.category_raw, u.category_key, u.tags_json, u.context, p.structure_json FROM semantic_units u \
             JOIN pages p ON p.path = u.parent_path WHERE u.parent_path = ? AND u.unit_ref = ?",
        )
        .and_then(|mut statement| {
            statement.query_row([path, &unit.key], |row| {
                Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?, row.get(4)?))
            })
        })
        .map_err(reader.fail(UNPORTED))?;
    let summary: Value = serde_json::from_str(&structure).map_err(|_| UNPORTED)?;
    let carriers = &summary["prose_carriers"];
    let none = |name: &str| carriers[name].as_array().is_some_and(Vec::is_empty);
    // The worker may put what a link names in the place of the link.
    let links = |text: &str| text.contains(['[', '<']) || text.contains("://");
    let plain = page.media_type.is_none()
        && page.superseded_by.is_empty()
        && !page.title.contains('[')
        && !(stored.attributed || stored.cut || stored.file.is_some())
        && carriers["format"] == 1
        && carriers["body_length"].as_u64() == Some(stored.body.chars().count() as u64)
        && none("owned")
        && none("withheld")
        && unit.relations.is_empty()
        && unit.rows.keys().all(|row| matches!(row.as_str(), "id" | "category" | "tags" | "context"))
        && found.content.is_ascii()
        && !links(&found.content)
        && !context.as_deref().is_some_and(links);
    let form = if unit.form == units::Form::Rich { "rich" } else { "compact" };
    let written = summary["structure"][form].as_array().and_then(|rows| rows.iter().find(|row| row["key"] == unit.key));
    let (Some(written), J::Obj(compact), true) = (written, hit, plain) else { return Err(UNPORTED) };
    let occurrence = Occurrence::deserialize(written).map_err(|_| UNPORTED)?;
    let span = occurrence.span(&stored.body)?;
    let mut full = Vec::new();
    for (name, value) in compact {
        let after = match name.as_str() {
            "unit_ref" => vec![("form", J::str(form)), ("category_raw", J::str(&raw)), ("category_key", J::str(&key))],
            "kind" => vec![("content", J::str(&found.content))],
            "excerpt" => vec![
                ("tags", J::from_compact(&tags).ok_or(UNPORTED)?),
                ("context", context.as_ref().map_or(J::Null, J::str)),
                ("relations", J::Arr(Vec::new())),
            ],
            "source_anchor" => {
                vec![("source_span", span.clone()), ("source_hash", J::str(&occurrence.source_hash))]
            }
            _ => Vec::new(),
        };
        full.push((name, value));
        full.extend(after.into_iter().map(|(name, value)| (name.to_owned(), value)));
    }
    full.push(("signals".to_owned(), signals.clone()));
    Ok(J::Obj(full))
}

/// The units that rank best among all, each with its places and scores, in the order of the reply
/// (`find._find_semantic_units` with neither a category nor a kind). The word index proposes some and the vectors others.
/// Python takes its candidates for a ranking of `depth`, of which it keeps the first ones.
fn best(
    units: &Units, search: &State, asked: &Asked, scope: &str, vectors: Option<Vectors>, depth: usize, kept: usize,
) -> Result<Vec<(Found, J)>, Reason> {
    let window = (depth * 8).clamp(20, 200);
    let terms = asked.stems.iter().map(|stem| format!("\"{stem}\"")).collect::<Vec<_>>().join(" OR ");
    let (worded, more) =
        if terms.is_empty() { (Vec::new(), false) } else { units.best(scope, terms, window, &asked.list.filters)? };
    let (near, further) = match &vectors {
        Some(vectors) => units.nearest(scope, vectors, window, &asked.list.filters)?,
        None => (Vec::new(), false),
    };
    let mut places: HashMap<String, usize> = HashMap::new();
    let (mut found, mut standing): (Vec<Found>, Vec<Standing>) = (Vec::new(), Vec::new());
    let scored = worded.into_iter().map(|(unit, score)| (unit, Some(score), None));
    for (unit, words, vector) in scored.chain(near.into_iter().map(|(unit, score)| (unit, None, Some(score)))) {
        if let Some(at) = places.get(&unit.reference) {
            // Two pages under one id give their units one address each.
            if found[*at].key.parent_path != unit.key.parent_path {
                return Err(Reason::PageUnported);
            }
            standing[*at].vector = vector;
            continue;
        }
        let facts = units.pages.facts(&unit.key.parent_path)?;
        let superseded = search.policy.superseded(&facts)?;
        let (at, path) = (found.len(), Rc::from(unit.key.parent_path.as_str()));
        standing.push(Standing { rowid: at as i64, path, order: unit.key.source_order, superseded, words, vector });
        places.insert(unit.reference.clone(), at);
        found.push(unit);
    }
    if (more || further) && found.len() < depth {
        // Python says beside such hits that a unit may be missing (`_CANDIDATE_WINDOW_LANE`).
        return Err(UNPORTED);
    }
    // The index scored the units that it proposed. Where another one holds an asked word too, Python scores them again by
    // the words of these units alone (`find._python_unit_scores`).
    let stems = found.iter().map(|unit| units.stems(unit)).collect::<Result<Vec<_>, _>>()?;
    let holds = |stems: &String| stems.split(' ').any(|stem| asked.stems.iter().any(|asked| asked == stem));
    if stems.iter().zip(&standing).any(|(stems, unit)| holds(stems) != unit.words.is_some()) {
        let mut corpus = Corpus::new(&asked.stems);
        stems.iter().for_each(|stems| corpus.add(stems));
        standing.iter_mut().for_each(|unit| unit.words = None);
        corpus.scores(|at, score| standing[at].words = Some(score));
    }
    let [by_vector, by_words] = weights(search, asked, vectors.is_some())?;
    let ranked = unit_rank::best(&standing, [by_vector, by_words, 0.0], &search.ranking, kept)?;
    let mut found: Vec<Option<Found>> = found.into_iter().map(Some).collect();
    let taken = ranked.iter().map(|placed| {
        let unit = found.get_mut(placed.rowid as usize).and_then(Option::take).ok_or(Reason::BadFrame)?;
        unit.shows()?;
        Ok((unit, placed.signals()?))
    });
    taken.collect()
}

/// The weights of the lanes by meaning and by words, which count where both rank.
fn weights(search: &State, asked: &Asked, vectors: bool) -> Result<[f64; 2], Reason> {
    if !vectors {
        return Ok([0.0; 2]);
    }
    let [by_vector, by_words, ..] = search.ranking.weights(&search.policy, &asked.text, false)?;
    Ok([by_vector, by_words])
}

impl Asked {
    pub fn limit(&self) -> i64 {
        self.limit
    }

    pub fn text(&self) -> &str {
        &self.text
    }
}

/// Whether a search leaves something out, as Python says it beside the hits.
#[derive(Clone, Copy, Default)]
struct Gaps {
    /// A lane of the search did not run.
    failed: bool,
    /// Some of the ranked units have no vector.
    wordy: bool,
}

pub fn serve(
    request: &Request,
    admitted: &Ranked,
    asked: &Asked,
    page: &paging::Page,
    window: &mut Window,
    resident: &Arc<Resident>,
) -> Result<Reply, Reason> {
    let Ranked { read: state, search, vector, .. } = admitted;
    let control = window.control();
    let sidecar = search.vectors.as_ref().map(|vectors| Path::new(&vectors.sidecar.file));
    if let Some(sidecar) = sidecar {
        if !window.granted(sidecar) {
            return Err(Reason::VectorLane);
        }
        // The vectors' snapshot comes before the store's, so the store's log names every page that changed after it.
        window.read(sidecar)?;
    }
    read::recall_settled(window, state, &control)?;
    let revision = window.commit_seq;
    window.read(Path::new(STORE_FILE))?;
    let window = &*window;
    let conn = window.opened(Path::new(STORE_FILE))?;
    let reader = Reader {
        conn,
        control: &control,
        state,
    };
    current(&reader, search)?;
    search.listing.settled(&reader)?;
    let pages = search.pages(&reader);
    // A unit of such a page is missing, and Python says so beside the hits.
    if !pages.behind()?.is_empty() {
        return Err(Reason::DerivationBehind);
    }
    let answer = Answer { request, search, pages: &pages, asked, page, revision };
    let units = Units::new(&reader, &pages, &search.units, &search.listing, &asked.list)?;
    let scope = if asked.list.vault { "in_vault" } else { "in_kb" };
    let (depth, kept) = answer.depth();
    let meaning = match (&search.vectors, sidecar) {
        (Some(vectors), Some(name)) => {
            let sidecar = window.opened(name)?;
            let width = vectors.sidecar.width(sidecar)?;
            // The encoder loads beside them.
            let matrix = resident.units(sidecar, &request.store, name, width, &control)?;
            let query = vector.as_deref().ok_or(Reason::Warming)?;
            if width != query.len() {
                return Err(Reason::VectorLane);
            }
            Some((matrix, query, vectors.sidecar.withheld(conn, sidecar, &control)?))
        }
        _ => None,
    };
    let parser = reader.parser_version();
    let mut vectors = meaning
        .as_ref()
        .map(|(matrix, query, withheld)| Vectors::new(matrix, query, withheld, parser))
        .transpose()?;
    if asked.plain {
        let ranked = best(&units, search, asked, scope, vectors, depth, kept)?;
        let ranking: Vec<(&str, &str)> =
            ranked.iter().map(|(unit, _)| (unit.reference.as_str(), unit.key.parent_path.as_str())).collect();
        return answer.reply(&reader, &ranking, Gaps::default(), 0, |at| {
            let (unit, signals) = &ranked[at];
            let (hit, record) = units.hit(unit)?;
            Ok((hit, record, signals.clone()))
        });
    }
    // A later page says nothing of what no page of the search will show.
    let probe = asked.list.filters.of_projects() && page.cursor.is_none();
    // The store folds the case of ASCII alone, and Python takes no unit that the store leaves out (`Vocabulary::asked`).
    let probe = probe.then(|| fold::lower(&asked.text).ok_or(UNPORTED)).transpose()?.map(|lower| query::needles(&lower));
    let (mut corpus, mut standing, mut unfiled) = (Corpus::new(&asked.stems), Vec::new(), Vec::new());
    let (mut matched, mut near) = (false, false);
    units.members(scope, &asked.list.filters, Pass::Ranks(probe.as_deref()), |unit| {
        matched = true;
        if unit.unfiled {
            unfiled.push((unit.rowid, unit.path.clone()));
        }
        let mut score = None;
        if let Some(vectors) = &mut vectors {
            // The other units tell only whether the lane found anything.
            if unit.stems.is_some() || !near {
                score = vectors.score(&unit)?;
                near |= score.is_some();
            }
        }
        if let Some(stems) = unit.stems {
            corpus.add(stems);
            let (rowid, path, order) = (unit.rowid, unit.path.clone(), unit.order);
            standing.push(Standing { rowid, path, order, superseded: false, words: None, vector: score });
        }
        Ok(())
    })?;
    corpus.scores(|at, score| standing[at].words = Some(score));
    let superseded = |path: &str| pages.facts(path).and_then(|facts| search.policy.superseded(&facts));
    for page in standing.chunk_by_mut(|one, next| one.path == next.path) {
        if page.iter().any(|unit| unit.words.is_some() || unit.vector.is_some()) {
            let superseded = superseded(&page[0].path)?;
            page.iter_mut().for_each(|unit| unit.superseded = superseded);
        }
    }
    let gaps = Gaps { failed: matched && !near, wordy: near && standing.iter().any(|unit| unit.vector.is_none()) };
    // Python counts these as the hits of a search for the literal words, of which it reads one page.
    let mut last = Vec::new();
    for (rowid, path) in &unfiled {
        last.push((superseded(path)?, *rowid));
    }
    last.sort_by_key(|(superseded, _)| *superseded);
    let counted: Vec<i64> = last.into_iter().map(|(_, rowid)| rowid).take(asked.limit as usize).collect();
    let unfiled = units.at(&counted)?.len();
    let [by_vector, by_words] = weights(search, asked, vectors.is_some())?;
    let ranked = unit_rank::best(&standing, [by_vector, by_words, by_vector], &search.ranking, kept)?;
    let found = units.at(&ranked.iter().map(|unit| unit.rowid).collect::<Vec<_>>())?;
    let ranking: Vec<(&str, &str)> =
        found.iter().map(|unit| (unit.reference.as_str(), unit.key.parent_path.as_str())).collect();
    answer.reply(&reader, &ranking, gaps, unfiled, |at| {
        let (signals, (hit, mut record)) = (ranked[at].signals()?, units.hit(&found[at])?);
        if !asked.full {
            return Ok((hit, record, signals));
        }
        if !ranked[at].sure {
            return Err(UNPORTED);
        }
        let hit = detailed(&reader, &pages, hit, &found[at], &signals)?;
        record.fragment = serde_json::to_string(&hit).map_err(|_| UNPORTED)?;
        Ok((hit, record, signals))
    })
}

struct Answer<'a> {
    request: &'a Request,
    search: &'a State,
    pages: &'a Pages<'a>,
    asked: &'a Asked,
    page: &'a paging::Page,
    revision: Option<i64>,
}

impl Answer<'_> {
    /// How deep Python ranks, and how many of these units it keeps. While the release gate acts, Python looks for more hits
    /// than it keeps. A continued page is cut from all of the deepest ranking (`RankedPage.find_limit`).
    fn depth(&self) -> (usize, usize) {
        let continued = self.page.cursor.is_some();
        let limit = if continued { self.search.paging.depth } else { self.asked.limit };
        let most = |hits: i64| usize::try_from(hits).unwrap_or(0).min(query::MOST_HITS);
        let ranked = most(pagination::retrieval_limit(limit, self.search.release_gate.unwrap_or(0)));
        (ranked, if continued { ranked } else { most(limit) })
    }

    /// The page of a `ranking`, given as the address and the page of each unit. With `gaps` the end of the ranking proves
    /// nothing. `unfiled` is how many matches a project left out.
    fn reply(
        &self,
        reader: &Reader,
        ranking: &[(&str, &str)],
        gaps: Gaps,
        unfiled: usize,
        shown: impl Fn(usize) -> Result<(J, Record, J), Reason>,
    ) -> Result<Reply, Reason> {
        let Answer { request, search, pages, asked, page, revision } = *self;
        let digests: Vec<String> =
            ranking.iter().map(|(unit, path)| paging::hit_digest(&paging::identity(Some(unit), path, false))).collect();
        let depth = usize::try_from(search.paging.depth).unwrap_or(0);
        let open = gaps.failed || gaps.wordy || digests.len() >= depth;
        // Python offers no further page beside a first one that says so of its words.
        let cut = if gaps.wordy && page.cursor.is_none() { None } else { page.cut(&digests, open, depth) };
        let places = cut.as_ref().map_or_else(|| (0..ranking.len()).collect(), |cut| cut.shown.clone());
        let (mut hits, mut records, mut top) = (Vec::new(), Vec::new(), Vec::new());
        for at in places {
            checkpoint(reader)?;
            let (hit, record, signals) = shown(at)?;
            top.push(J::obj([("path", J::Null), ("type", J::Null), ("signals", signals)]));
            records.push(record);
            hits.push(hit);
        }
        let count = hits.len();
        let summary = match (&cut, count) {
            (Some(cut), _) => cut.summary(),
            (_, 0) => "Found no matches.".to_owned(),
            (_, 1) => "Found 1 match.".to_owned(),
            _ => format!("Found {count} matches."),
        };
        let summary = asked.list.note.iter().fold(summary, |summary, note| format!("{summary} {note}"));
        let mut reply = vec![("user_summary".to_owned(), J::str(summary)), ("hits".to_owned(), J::Arr(hits))];
        reply.extend(cut.iter().flat_map(|cut| cut.fields(&page.request)));
        // A unit has no page of its own that could speak for an entity, so the names alone do (`_hit_facts`).
        let gated = search.release_gate.is_some();
        let named = asked.cue.as_ref().map(|cue| referents::resolve(reader, pages, &search.referents, cue, &[], &[], gated));
        if let Some((block, entities)) = named.transpose()?.flatten() {
            reply.push(("referents".to_owned(), block));
            for entity in entities {
                records.push(entity.record(pages)?);
            }
        }
        let left = (unfiled > 0).then(|| unfiled::notice(unfiled));
        let Notices { failed, words_only } = &search.unit_notices;
        let said = [gaps.failed.then_some(failed), gaps.wordy.then_some(words_only), left.as_ref()];
        let notice = said.into_iter().flatten().map(String::as_str).collect::<Vec<_>>().join(" ");
        if !notice.is_empty() {
            reply.push(("notice".to_owned(), J::str(notice)));
        }
        let step = match cut.as_ref().and_then(paging::Cut::next) {
            Some(next) => search.paging.step(next, count)?,
            None if count == 0 && !cut.as_ref().is_some_and(paging::Cut::continued) => Some(Moves::step(&search.moves.miss)?),
            None => None,
        };
        if let Some(step) = step {
            reply.push(("next_action".to_owned(), step));
        }
        let logged = J::obj([
            ("kind", J::str("query_log")),
            ("query", J::str(&asked.text)),
            ("mode", J::str("hybrid")),
            ("scope", J::str(if asked.list.vault { "vault" } else { "kb" })),
            ("filters", asked.list.filters.logged()),
            ("limit", J::Int(asked.limit)),
            ("rerank", asked.rerank.map_or(J::Null, J::Bool)),
            ("prefer_compiled", J::Bool(true)),
            ("prefer_used", J::Bool(false)),
            ("graph", J::Bool(true)),
            ("n_results", J::Int(count as i64)),
            ("top_k", J::Arr(top)),
        ]);
        Ok(Reply {
            id: Some(request.id.clone()),
            status: Status::Served,
            reason: None,
            reply: J::Obj(reply),
            records,
            intents: vec![logged],
            revision,
            timings: Timings::default(),
        })
    }
}
