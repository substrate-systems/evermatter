//! What a finding says of a name that recurs (`audit._entity_recurrence_finding` and the end of
//! `entity_recurrence.aggregate`).

use std::collections::{BTreeMap, BTreeSet};

use crate::json::J;
use crate::sha256;

use super::super::super::finding::Finding;
use super::entities::{Entity, Near};
use super::frames::{digest, Frame};
use super::{Row, Rules, CATEGORY};

/// What the frames of a name ask for.
#[derive(Clone, Copy)]
pub enum State {
    Promotion,
    Hydration,
    Ambiguous,
}

impl State {
    fn name(self) -> &'static str {
        match self {
            State::Promotion => "promotion",
            State::Hydration => "hydration",
            State::Ambiguous => "ambiguous",
        }
    }

    fn detail(self) -> &'static str {
        match self {
            State::Promotion => "has no active exact or alias Entity match",
            State::Hydration => "has one active Entity with disconnected durable contexts",
            State::Ambiguous => "has several exact/alias matches or incompatible evidence components",
        }
    }
}

fn texts<'t, T: AsRef<str> + 't>(texts: impl IntoIterator<Item = T>) -> J {
    J::Arr(texts.into_iter().map(|text| J::str(text.as_ref())).collect())
}

fn number(count: usize) -> J {
    J::Int(count as i64)
}

fn or_null(text: Option<&str>) -> J {
    text.map_or(J::Null, J::str)
}

/// A sorted set as far as it is shown, and its size.
struct Bounded<'t> {
    shown: Vec<&'t str>,
    count: usize,
}

impl<'t> Bounded<'t> {
    fn of(texts: impl IntoIterator<Item = &'t str>, most: usize) -> Bounded<'t> {
        let texts: BTreeSet<&str> = texts.into_iter().collect();
        Bounded { count: texts.len(), shown: texts.into_iter().take(most).collect() }
    }

    fn left(&self) -> J {
        number(self.count - self.shown.len())
    }
}

/// The five fields by which a reply tells of a bounded set: `names` are its own, of its size, and the rest of the others.
fn bounded(fields: &mut Vec<(&'static str, J)>, names: [&'static str; 4], set: &Bounded) {
    let [list, count, returned, omitted] = names;
    fields.extend([
        (list, texts(&set.shown)),
        (count, number(set.count)),
        (returned, number(set.shown.len())),
        (omitted, set.left()),
    ]);
}

const TYPES: [&str; 4] = ["type_cues", "type_cue_count", "returned_type_cue_count", "omitted_type_cue_count"];
const ACTIVE: [&str; 4] =
    ["active_type_cues", "active_type_cue_count", "returned_active_type_cue_count", "omitted_active_type_cue_count"];
const CUES: [&str; 4] = ["family_cues", "family_cue_count", "returned_family_cue_count", "omitted_family_cue_count"];
const FAMILIES: [&str; 4] =
    ["entity_families", "entity_family_count", "returned_entity_family_count", "omitted_entity_family_count"];

/// `EvidenceContext.as_dict`.
fn context(rules: &Rules, fingerprint: &str, row: &Row) -> J {
    let Frame { identity, display, kind, predicate, cue, anchor, types, families, skeleton, facet, context, excerpt } = row.frame;
    let types = Bounded::of(types.iter().map(String::as_str), rules.most_taxonomy);
    let families = Bounded::of(families.iter().map(String::as_str), rules.most_taxonomy);
    let mut fields = vec![
        ("identity", J::str(identity)),
        ("display", J::str(display)),
        ("path", J::str(row.page)),
        ("origin", J::str(&row.origin)),
        ("frame_type", J::str(*kind)),
        ("predicate_id", J::str(predicate)),
        ("cue", J::str(cue)),
        ("resolved_entity_ref", or_null(anchor.as_deref())),
    ];
    bounded(&mut fields, TYPES, &types);
    bounded(&mut fields, ACTIVE, &types);
    bounded(&mut fields, CUES, &families);
    bounded(&mut fields, FAMILIES, &families);
    fields.extend([
        ("clause_skeleton", J::str(skeleton)),
        ("facet_hash", J::str(facet)),
        ("context_hash", J::str(context)),
        ("excerpt", J::str(excerpt)),
        ("grammar_version", J::str(&rules.grammar.version)),
        ("predicate_table_digest", J::str(&rules.grammar.digest)),
        ("registry_fingerprint", J::str(fingerprint)),
    ]);
    J::obj(fields)
}

/// `entity_recurrence._component_payload`.
fn component(rules: &Rules, rows: &[Row]) -> J {
    let most = rules.most_values;
    let sets = [
        (["pages", "page_count", "returned_page_count", "pages_truncated"], Bounded::of(rows.iter().map(|row| row.page), most)),
        (
            ["origins", "origin_count", "returned_origin_count", "origins_truncated"],
            Bounded::of(rows.iter().map(|row| row.origin.as_str()), most),
        ),
        (
            ["facet_hashes", "facet_count", "returned_facet_count", "facets_truncated"],
            Bounded::of(rows.iter().map(|row| row.frame.facet.as_str()), most),
        ),
        (
            ["family_cues", "family_cue_count", "returned_family_cue_count", "family_cues_truncated"],
            Bounded::of(rows.iter().flat_map(|row| &row.frame.families).map(String::as_str), most),
        ),
        (
            [
                "resolved_entity_refs", "resolved_entity_ref_count", "returned_resolved_entity_ref_count",
                "resolved_entity_refs_truncated",
            ],
            Bounded::of(rows.iter().filter_map(|row| row.frame.anchor.as_deref()), most),
        ),
    ];
    let mut fields = Vec::new();
    for (names, set) in &sets {
        bounded(&mut fields, *names, set);
    }
    let mut contexts: Vec<&String> = rows.iter().map(|row| &row.frame.context).collect();
    contexts.sort();
    fields.push(("component_fingerprint", J::Str(digest(&texts(contexts)))));
    J::obj(fields)
}

/// What the meta of a finding holds. Every finding has every field, and one of links alone has most of them empty.
struct Meta<'m> {
    reasons: Vec<&'m str>,
    candidate: &'m str,
    identity: &'m str,
    pages: Vec<&'m str>,
    page_count: usize,
    near: &'m Near<'m>,
    state: State,
    origins: Bounded<'m>,
    contexts: Vec<J>,
    context_count: usize,
    contexts_left: usize,
    facets: Vec<J>,
    facet_count: usize,
    types: Bounded<'m>,
    families: Bounded<'m>,
    memberships: BTreeSet<&'m str>,
    beside: BTreeSet<&'m str>,
    matches: &'m [&'m Entity],
    apart: Vec<J>,
    apart_count: usize,
    batch: Vec<J>,
    loose_count: usize,
    batch_fingerprint: Option<String>,
    /// The version of the grammar and the digest of its words, for a finding of frames.
    grammar: Option<(&'m str, &'m str)>,
    registry: Option<&'m str>,
    evidence: Option<String>,
    signal: String,
}

impl Meta<'_> {
    fn into_json(self, rules: &Rules) -> J {
        let near = self.near.shown.iter().take(rules.most_near);
        let near: Vec<J> = near
            .map(|(entity, words)| {
                J::obj([("path", J::str(&entity.path)), ("title", J::str(&entity.title)), ("shared_tokens", texts(words))])
            })
            .collect();
        let near_left = number(self.near.count - near.len());
        let resolutions: Vec<J> = self
            .matches
            .iter()
            .take(rules.most_resolutions)
            .map(|entity| {
                let by = if super::frames::key(&entity.title) == self.identity { "title" } else { "alias" };
                J::obj([
                    ("path", J::str(&entity.path)),
                    ("title", J::str(&entity.title)),
                    ("entity_type", J::str(&entity.kind)),
                    ("entity_family", J::str(&entity.family)),
                    ("matched_by", J::str(by)),
                ])
            })
            .collect();
        let resolved = match (self.state, &resolutions[..]) {
            (State::Hydration, [only]) => only.clone(),
            _ => J::Null,
        };
        let mut fields = vec![
            ("reasons", texts(&self.reasons)),
            ("candidate", J::str(self.candidate)),
            ("identity", J::str(self.identity)),
            ("review_partition", J::str(self.identity)),
            ("pages_truncated", number(self.page_count - self.pages.len())),
        ];
        fields.splice(4..4, [("pages", texts(&self.pages)), ("page_count", number(self.page_count))]);
        fields.extend([
            ("near_matches", J::Arr(near)),
            ("near_match_count", number(self.near.count)),
            ("near_matches_truncated", near_left),
            ("candidate_state", J::str(self.state.name())),
            ("origins", texts(&self.origins.shown)),
            ("origin_count", number(self.origins.count)),
            ("origins_truncated", self.origins.left()),
            ("contexts", J::Arr(self.contexts)),
            ("context_count", number(self.context_count)),
            ("contexts_truncated", number(self.contexts_left)),
            ("facets_truncated", number(self.facet_count - self.facets.len())),
        ]);
        let at = fields.len() - 1;
        fields.splice(at..at, [("material_facets", J::Arr(self.facets)), ("facet_count", number(self.facet_count))]);
        bounded(&mut fields, TYPES, &self.types);
        bounded(&mut fields, ACTIVE, &self.types);
        fields.push(("unresolved_type_cues", J::Arr(Vec::new())));
        bounded(&mut fields, FAMILIES, &self.families);
        fields.extend([
            ("role_or_membership_language", texts(&self.memberships)),
            ("co_occurring_resolved_entities", texts(&self.beside)),
            ("omitted_resolution_candidate_count", number(self.matches.len() - resolutions.len())),
            ("resolved_entity", resolved),
        ]);
        let at = fields.len() - 2;
        fields.insert(at, ("resolution_candidates", J::Arr(resolutions)));
        let apart = self.apart.len();
        fields.extend([
            ("incompatible_components", J::Arr(self.apart)),
            ("incompatible_component_count", number(self.apart_count)),
            ("returned_incompatible_component_count", number(apart)),
            ("incompatible_components_truncated", number(self.apart_count - apart)),
            ("remaining_disconnected_count", number(self.loose_count - self.batch.len())),
            ("batch_fingerprint", or_null(self.batch_fingerprint.as_deref())),
            ("grammar_version", or_null(self.grammar.map(|(version, _)| version))),
            ("predicate_table_digest", or_null(self.grammar.map(|(_, digest)| digest))),
            ("registry_fingerprint", or_null(self.registry)),
            ("evidence_fingerprint", or_null(self.evidence.as_deref())),
            ("signal_version", J::Str(self.signal)),
        ]);
        let at = fields.len() - 7;
        fields.splice(at..at, [
            ("disconnected_contexts", J::Arr(self.batch)),
            ("disconnected_context_count", number(self.loose_count)),
        ]);
        J::obj(fields)
    }
}

fn finding(path: &str, detail: String, fix: &str, meta: J) -> Finding {
    Finding {
        category: CATEGORY,
        severity: "info",
        path: path.to_owned(),
        detail,
        proposed_fix: Some(fix.to_owned()),
        paths: Vec::new(),
        meta: Some(meta),
        decided_by: Vec::new(),
    }
}

/// A name that several pages link and that no page and no entity has.
pub fn linked(rules: &Rules, identity: &str, pages: &BTreeMap<&str, String>, near: &Near) -> Finding {
    let (first, candidate) = pages.iter().next().expect("a page links the name");
    let titles: Vec<&str> = near.shown.iter().take(rules.most_near).map(|(entity, _)| entity.title.as_str()).collect();
    let nearest = if titles.is_empty() { String::new() } else { format!(" (nearest registry names: {})", titles.join(", ")) };
    let none = || Bounded { shown: Vec::new(), count: 0 };
    let meta = Meta {
        reasons: vec![&rules.unresolved],
        candidate,
        identity,
        pages: pages.keys().copied().collect(),
        page_count: pages.len(),
        near,
        state: State::Promotion,
        origins: none(),
        contexts: Vec::new(),
        context_count: pages.len(),
        contexts_left: 0,
        facets: Vec::new(),
        facet_count: 0,
        types: none(),
        families: none(),
        memberships: BTreeSet::new(),
        beside: BTreeSet::new(),
        matches: &[],
        apart: Vec::new(),
        apart_count: 0,
        batch: Vec::new(),
        loose_count: 0,
        batch_fingerprint: None,
        grammar: None,
        registry: None,
        evidence: None,
        signal: sha256::hex_digest(identity.as_bytes())[..16].to_owned(),
    };
    finding(
        first,
        format!(
            "[[{candidate}]] is linked from {} distinct pages and resolves to neither a page nor a registry entity{nearest}",
            pages.len()
        ),
        "Surfaced for REVIEW only — a count of how often the corpus reaches for this name, not a judgment that an entity is \
         missing. Check the near-matches first: a recurring name is often one the registry already holds under a different \
         spelling, and an alias belongs on that page rather than on a new one. If it is genuinely a new entity, creating it is \
         your call, as is creating the linked page itself. Nothing is auto-created.",
        meta.into_json(rules),
    )
}

/// A name that frames of plain text tell of.
pub struct Found<'f> {
    pub identity: &'f str,
    pub state: State,
    /// Every row by page and context, those that no link joins to the entity, and the groups that tell of different things.
    pub rows: Vec<Row<'f>>,
    pub loose: Vec<Row<'f>>,
    pub apart: Vec<Vec<Row<'f>>>,
    pub matches: Vec<&'f Entity>,
    pub near: Near<'f>,
    pub linked: &'f BTreeMap<&'f str, String>,
}

impl Found<'_> {
    pub fn finding(&self, rules: &Rules, fingerprint: &str, is_linked: bool) -> Finding {
        let rows = &self.rows;
        let shown = |row: &Row| context(rules, fingerprint, row);
        let display = rows.iter().map(|row| (row.page, &row.frame.display)).min().expect("the name has rows").1;
        let pages: BTreeSet<&str> = rows.iter().map(|row| row.page).chain(self.linked.keys().copied()).collect();
        // Of rows with one facet the last one speaks for it.
        let facets: BTreeMap<&str, &Frame> = rows.iter().map(|row| (row.frame.facet.as_str(), row.frame)).collect();
        let families = || rows.iter().flat_map(|row| &row.frame.families).map(String::as_str);
        let types = rows.iter().flat_map(|row| &row.frame.types).map(String::as_str);
        let contexts = |rows: &[Row]| texts(rows.iter().map(|row| row.frame.context.clone()).collect::<BTreeSet<_>>());
        let grammar = || {
            [
                ("grammar", J::str(&rules.grammar.version)),
                ("predicate_table", J::str(&rules.grammar.digest)),
                ("registry", J::str(fingerprint)),
                ("facets", texts(facets.keys())),
            ]
        };
        let evidence = digest(&J::obj(grammar().into_iter().chain([("contexts", contexts(rows))])));
        let signal = digest(&J::obj(grammar().into_iter().chain([
            ("state", J::str(self.state.name())),
            ("disconnected_contexts", contexts(&self.loose)),
            ("targets", texts(self.matches.iter().map(|entity| &entity.path))),
            ("families", texts(families().collect::<BTreeSet<_>>())),
        ])));
        let batch = &self.loose[..self.loose.len().min(rules.batch)];
        let target = match self.state {
            State::Hydration => J::str(&self.matches[0].path),
            _ => J::Null,
        };
        let pairs = batch.iter().map(|row| texts([row.page, row.frame.context.as_str()])).collect();
        let batch_fingerprint = digest(&J::obj([
            ("identity", J::str(self.identity)),
            ("target", target),
            ("contexts", J::Arr(pairs)),
            ("signal_version", J::str(&signal)),
        ]));
        let origins = Bounded::of(rows.iter().map(|row| row.origin.as_str()), rules.most_origins);
        let facet = |(hash, frame): (&&str, &&Frame)| {
            J::obj([
                ("facet_hash", J::str(*hash)),
                ("frame_type", J::str(frame.kind)),
                ("predicate_id", J::str(&frame.predicate)),
                ("cue", J::str(&frame.cue)),
                ("resolved_entity_ref", or_null(frame.anchor.as_deref())),
                ("clause_skeleton", J::str(&frame.skeleton)),
            ])
        };
        let first = pages.iter().next().expect("the name has a page");
        let detail = format!(
            "{display} recurs through deterministic identity frames across {} pages and {} independent origins; candidate state is \
             {} because it {}",
            pages.len(),
            origins.count,
            self.state.name(),
            self.state.detail()
        );
        let is_role = |predicate: &&str| rules.memberships.iter().any(|start| predicate.starts_with(start));
        let shown_rows = &rows[..rows.len().min(rules.most_contexts)];
        let unresolved = is_linked.then_some(rules.unresolved.as_str());
        let meta = Meta {
            reasons: unresolved.into_iter().chain([rules.ordinary.as_str()]).collect(),
            candidate: display,
            identity: self.identity,
            pages: pages.iter().take(rules.most_contexts).copied().collect(),
            page_count: pages.len(),
            near: &self.near,
            state: self.state,
            origins,
            contexts: shown_rows.iter().map(shown).collect(),
            context_count: rows.len(),
            contexts_left: rows.len() - shown_rows.len(),
            facets: facets.iter().take(rules.most_facets).map(facet).collect(),
            facet_count: facets.len(),
            types: Bounded::of(types, rules.most_taxonomy),
            families: Bounded::of(families(), rules.most_taxonomy),
            memberships: facets.values().take(rules.most_facets).map(|frame| frame.predicate.as_str()).filter(is_role).collect(),
            beside: shown_rows.iter().filter_map(|row| row.frame.anchor.as_deref()).collect(),
            matches: &self.matches,
            apart: self.apart.iter().take(rules.most_components).map(|rows| component(rules, rows)).collect(),
            apart_count: self.apart.len(),
            batch: batch.iter().map(shown).collect(),
            loose_count: self.loose.len(),
            batch_fingerprint: Some(batch_fingerprint),
            grammar: Some((&rules.grammar.version, &rules.grammar.digest)),
            registry: Some(fingerprint),
            evidence: Some(evidence),
            signal,
        };
        finding(
            first,
            detail,
            "Review the bounded categorical evidence. Resolve ambiguity before choosing anything; promote only through the \
             governed Entity writer, or hydrate the single resolved Entity by connecting the returned contexts. This audit is \
             read-only and authors no plan or mutation.",
            meta.into_json(rules),
        )
    }
}
