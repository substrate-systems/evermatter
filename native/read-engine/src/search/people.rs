//! Face membership is by original, before any ranker or media-sidecar spelling is applied.

use std::collections::{BTreeMap, HashMap, HashSet};
use std::path::Path;

use rusqlite::OptionalExtension;
use serde::Deserialize;

use crate::protocol::{Reason, Reply, Request};
use crate::read::{self, Reader};
use crate::store::{Window, STORE_FILE};

use super::{
    excerpt, filters::Eligible, graph, links, pages::Pages, Ranked, Query, Ranks, Run, Selected,
    Shown,
};

const INDEX: &str = "faces/index.sqlite";
const PEOPLE: &str = "faces/people.sqlite";

#[derive(Deserialize)]
pub(super) struct Restriction {
    names: Vec<String>,
    generation: String,
    pub picture_words: bool,
}

pub(super) fn restriction(request: &Request) -> Result<Option<Restriction>, Reason> {
    let Some(value) = request.args.get("people").filter(|value| !value.is_null()) else {
        return Ok(None);
    };
    let names = value.as_array().ok_or(Reason::PeopleUnported)?;
    if names.is_empty() {
        return Ok(None);
    }
    if names.len() > 64 || !names.iter().all(|name| name.is_string()) {
        return Err(Reason::PeopleUnported);
    }
    let restriction: Restriction = request
        .state
        .get("people")
        .cloned()
        .and_then(|state| serde_json::from_value(state).ok())
        .ok_or(Reason::PeopleStore)?;
    if restriction.names.is_empty() || restriction.names.len() > names.len() {
        return Err(Reason::PeopleStore);
    }
    Ok(Some(restriction))
}

impl Restriction {
    pub fn paths(&self, window: &mut Window, limit: usize) -> Result<Vec<String>, Reason> {
        let control = window.control();
        let check = || control.stop_reason().map_or(Ok(()), Err);
        let fail = |_| control.stop_reason().unwrap_or(Reason::PeopleStore);
        let (index, people) = (Path::new(INDEX), Path::new(PEOPLE));
        if !window.granted(index) {
            return Err(Reason::PeopleStore);
        }
        let version =
            |db: &rusqlite::Connection| match db
                .query_row("PRAGMA user_version", [], |row| row.get::<_, i64>(0))
            {
                Ok(0 | 1) => Ok(()),
                Ok(_) => Err(Reason::PeopleStore),
                Err(error) => Err(fail(error)),
            };
        let open = |window: &mut Window, path: &Path| {
            let db = window.read(path).map_err(|reason| {
                if reason == Reason::StoreError {
                    Reason::PeopleStore
                } else {
                    reason
                }
            })?;
            version(db)
        };
        open(window, index)?;
        let generation: Option<String> = window.opened(index)?.query_row(
            "SELECT epoch || ':' || generation FROM face_setting WHERE id = 1 AND enabled = 1 AND unavailable IS NULL",
            [], |row| row.get(0),
        ).optional().map_err(fail)?;
        if generation.as_ref() != Some(&self.generation) {
            return Err(Reason::PeopleStore);
        }
        if !window.granted(people) {
            return Err(Reason::PeopleUnknown);
        }
        open(window, people)?;
        let people = window.opened(people)?;
        let index = window.opened(index)?;

        // `person_pages` knows a name through a named group, also when that group has no faces.
        let mut owners = BTreeMap::new();
        let mut groups = people.prepare_cached(
            "SELECT l.group_id FROM people p CROSS JOIN group_people l INDEXED BY group_people_by_person \
             ON l.person_id = p.id WHERE p.folded_name = ? LIMIT ?",
        ).map_err(fail)?;
        let mut remaining = limit.max(4) * 16;
        for (person, name) in self.names.iter().enumerate() {
            check()?;
            let mut rows = groups
                .query(rusqlite::params![name, remaining as i64 + 1])
                .map_err(fail)?;
            if let Some(first) = rows.next().map_err(fail)? {
                let mut row = Some(first);
                while let Some(group) = row {
                    check()?;
                    remaining = remaining.checked_sub(1).ok_or(Reason::PeopleDepth)?;
                    owners.insert(group.get::<_, i64>(0).map_err(fail)?, person);
                    row = rows.next().map_err(fail)?;
                }
            } else {
                return Err(Reason::PeopleUnknown);
            }
        }

        // A group can have repeated detections, and a person can own several groups. Count each person once per original.
        let mut first = index.prepare_cached(
            "SELECT page FROM faces INDEXED BY faces_by_group WHERE group_id = ? ORDER BY page LIMIT 1",
        ).map_err(fail)?;
        let mut next = index.prepare_cached(
            "SELECT page FROM faces INDEXED BY faces_by_group WHERE group_id = ? AND page > ? ORDER BY page LIMIT 1",
        ).map_err(fail)?;
        let mut originals = HashMap::<String, u64>::new();
        for (group, person) in owners {
            check()?;
            let mut page: Option<String> = first
                .query_row([group], |row| row.get(0))
                .optional()
                .map_err(fail)?;
            while let Some(path) = page {
                check()?;
                remaining = remaining.checked_sub(1).ok_or(Reason::PeopleDepth)?;
                page = next
                    .query_row(rusqlite::params![group, path], |row| row.get(0))
                    .optional()
                    .map_err(fail)?;
                *originals.entry(path).or_default() |= 1 << person;
            }
        }
        let all = u64::MAX >> (64 - self.names.len());
        let mut paths = Vec::new();
        for (original, seen) in originals {
            check()?;
            if seen == all {
                // Markdown originals have protected and unprotected spellings. A face row of that shape needs Python.
                if original.to_ascii_lowercase().ends_with(".md")
                    || original
                        .split('/')
                        .any(|part| matches!(part, "" | "." | ".."))
                    || original.contains(['\\', '\0'])
                {
                    return Err(Reason::PeopleUnported);
                }
                paths.push(format!("{original}.md"));
            }
        }
        Ok(paths)
    }
}

/// The shared word rankers and dataset lane still read outside the member set.
/// Give them only a bounded corpus, and leave the full-width vector lanes to Python.
pub(super) fn words_fit(
    window: &Window,
    search: &super::State,
    limit: usize,
) -> Result<(), Reason> {
    if search.vectors.is_some() || search.images.is_some() {
        return Err(Reason::PeopleUnported);
    }
    let conn = window.opened(Path::new(STORE_FILE))?;
    let bound = limit.max(4) * 64;
    let wide: bool = conn
        .query_row(
            "SELECT EXISTS(SELECT 1 FROM pages LIMIT 1 OFFSET ?1) \
         OR EXISTS(SELECT 1 FROM store_pages LIMIT 1 OFFSET ?1)",
            [bound as i64],
            |row| row.get(0),
        )
        .map_err(|error| window.failure(&error))?;
    if wide {
        Err(Reason::PeopleDepth)
    } else {
        window.check()
    }
}

/// Read the catalogue by member key. Parent emission can give the hit another page's text or date.
fn members(
    reader: &Reader,
    pages: &Pages,
    visual: &HashSet<String>,
    query: &Query,
    paths: &[String],
) -> Result<Vec<(String, i64, String)>, Reason> {
    let sql = format!(
        "SELECT rowid, updated, in_vault, {}, is_nav, emitted_parent_path, \
         json_extract(ranking_json, '$.media_type') FROM pages \
         WHERE path = ? AND eligibility_view_json IS NOT NULL",
        query.scope()
    );
    let fail = reader.fail(Reason::PeopleUnported);
    let mut statement = reader.conn.prepare_cached(&sql).map_err(&fail)?;
    let mut members = Vec::new();
    for path in paths {
        reader.control.stop_reason().map_or(Ok(()), Err)?;
        let (row, updated, in_vault, in_scope, nav, parent, media): (
            _,
            _,
            bool,
            bool,
            bool,
            Option<String>,
            Option<String>,
        ) = statement
            .query_row([path], |row| {
                Ok((
                    row.get(0)?,
                    row.get(1)?,
                    row.get(2)?,
                    row.get(3)?,
                    row.get(4)?,
                    row.get(5)?,
                    row.get(6)?,
                ))
            })
            .map_err(&fail)?;
        if !in_vault
            || nav
            || (query.norm.is_empty() && !in_scope)
            || parent.is_some()
            || !media.as_ref().is_some_and(|kind| visual.contains(kind))
        {
            return Err(Reason::PeopleUnported);
        }
        if pages.behind()?.touches(path) {
            return Err(Reason::DerivationBehind);
        }
        if pages.admissible(path)? {
            members.push((path.clone(), row, updated));
        }
    }
    Ok(members)
}

pub(super) fn eligible(
    reader: &Reader,
    pages: &Pages,
    visual: &HashSet<String>,
    query: &Query,
    paths: Vec<String>,
) -> Result<Eligible, Reason> {
    let mut keys = HashSet::new();
    let mut rows = Vec::new();
    for (path, row, _) in members(reader, pages, visual, query, &paths)? {
        reader.control.stop_reason().map_or(Ok(()), Err)?;
        keys.insert(path);
        rows.push(row);
    }
    Eligible::keyed(keys, rows)
}

pub(super) fn browse(
    request: &Request,
    admitted: &Ranked,
    query: &Query,
    window: &mut Window,
    paths: &[String],
) -> Result<Reply, Reason> {
    let Ranked {
        read: state,
        search,
        ..
    } = admitted;
    let control = window.control();
    read::recall_settled(window, state, &control)?;
    let reader = Reader {
        conn: window.opened(Path::new(STORE_FILE))?,
        control: &control,
        state,
    };
    super::current(&reader, search)?;
    let pages = search.pages(&reader);
    if !pages.behind()?.is_empty() {
        return Err(Reason::DerivationBehind);
    }
    let mut members = members(&reader, &pages, &search.visual_kinds, query, paths)?;
    members.sort_unstable_by(|(a, _, date_a), (b, _, date_b)| (date_b, b).cmp(&(date_a, a)));
    let mut selected = Vec::new();
    for (path, _, date) in members.into_iter().take(query.pool) {
        window.check()?;
        let page = pages.page(&path)?;
        let updated = if page.updated.is_empty() {
            "0000-00-00"
        } else {
            &page.updated
        };
        if updated != date {
            return Err(Reason::PeopleUnported);
        }
        let stored = pages.stored(&path, &page)?;
        let shown = Shown {
            excerpt: excerpt::leading(&stored.text.body, Some(query).filter(|query| !query.norm.is_empty()), query.whole_links)
                .map_err(|_| Reason::PageUnported)?,
            passage: None,
            said: None,
            quoted: false,
        };
        selected.push(Selected {
            path,
            page,
            stored,
            shown,
            seen: None,
            scene: None,
            lender: None,
        });
    }
    let run = Run {
        reader: &reader,
        search,
        query,
        page: None,
        cue: None,
        pages: &pages,
        eligible: None,
        only_visual: true,
        by_person: true,
        depth: query.pool,
        meaning: None,
        pictures: None,
        found: &[],
        unfiled: &[],
    };
    let ranks = Ranks {
        bm25: HashMap::new(),
        keyword: HashMap::new(),
        vector: HashMap::new(),
        clip: HashMap::new(),
        expansion: graph::Expansion::default(),
    };
    run.render(request, selected, &ranks, window.revision)
}

/// The ordinary renderer records titles it rewrites. A person hit can also show the link as authored.
pub(super) fn named(links: &mut links::Links, mut text: &str) -> Result<(), Reason> {
    if text.contains("](") {
        return Err(Reason::PeopleUnported);
    }
    while let Some(at) = text.find("[[") {
        links.reader.control.stop_reason().map_or(Ok(()), Err)?;
        text = &text[at..];
        if let Some((target, _, length)) = links::link(text) {
            if let Some(path) = links.target(links::page_part(target), |_| Ok(true))? {
                links.named.insert(path);
            }
            text = &text[length..];
        } else {
            text = &text[2..];
        }
    }
    Ok(())
}
