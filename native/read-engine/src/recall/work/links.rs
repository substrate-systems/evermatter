//! The pages that the task's leads are linked with, ranked, and the line of a page that explains each link
//! (`working_set.attach_task_links`, `read_connections`).

use std::borrow::Cow;
use std::collections::{BTreeMap, HashMap, HashSet};
use std::rc::Rc;

use rusqlite::Connection as Store;
use serde::Deserialize;

use crate::derive::units::{line_start, words_beside_a_link};
use crate::fold;
use crate::protocol::Reason;
use crate::read::Reader;
use crate::recall::catalogue::Carrier;
use crate::recall::text::unlinked;
use crate::search::graph;
use crate::search::links::{link, Found, Links, Page};
use crate::search::pages::Pages;
use crate::search::query::{breaks, space};
use crate::search::units;

/// `read_engine_recall_work._links`.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// The links that a lead lists (`TASK_LINKS_PER_CANDIDATE`).
    per_lead: usize,
    /// The links by name alone that are read of a lead in each direction.
    by_name: usize,
    /// The rank of each relation that has one, by its key.
    ranks: HashMap<String, Rank>,
    /// The rank of a relation that no registry has, and of a link without a relation.
    unknown: Rank,
    unnamed: Rank,
    /// The rank of a relation that has ended.
    ended: i64,
    /// The planning states whose class is open.
    open: HashSet<String>,
    /// The most characters of a reason, and what stands between the relation and its words.
    most: usize,
    separator: String,
    /// The units whose relations to one page share its reason, the fewest characters of each, and what stands between them.
    units: usize,
    unit_least: usize,
    between: String,
    /// The most characters of a page's first paragraph (`working_set_index.LEDE_MAX_CHARS`).
    lede: usize,
}

/// `_connection_tier` of one relation, to another page and to a collection.
#[derive(Clone, Copy, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Rank {
    outbound: [i64; 2],
    inbound: [i64; 2],
}

/// `working_set.Connection`.
#[derive(Clone, Debug, PartialEq)]
pub struct Connection {
    pub relation: String,
    pub direction: &'static str,
    pub origin: String,
    pub path: String,
    pub reference: String,
    pub title: String,
    pub rank: i64,
    pub ended: bool,
    /// The line of the unit's row that holds it, and the other units that link the same two pages.
    row: Option<usize>,
    more: Vec<Row>,
}

/// A relation that a unit's row holds.
#[derive(Clone, Debug, PartialEq)]
struct Row {
    relation: String,
    direction: &'static str,
    line: usize,
}

/// The connections of one lead that it lists, how many more were read, and whether there are more than were read.
#[derive(Debug, Default, PartialEq)]
pub struct Connected {
    pub listed: Vec<Connection>,
    pub omitted: usize,
    pub truncated: bool,
}

/// What the connections are read from.
pub struct Basis<'a> {
    pub reader: &'a Reader<'a>,
    pub pages: &'a Pages<'a>,
    pub graph: &'a graph::Config,
    pub units: &'a units::Vocabulary,
    pub today: (u32, u32, u32),
    /// The catalogue's pages, by their paths.
    pub carriers: &'a HashMap<String, Carrier>,
    pub rules: &'a Rules,
}

/// One edge between a lead and another page (`epistemic_graph.GraphNeighbor`), with the place that orders it.
struct Neighbour {
    seed: String,
    place: (String, i64),
    other: String,
    direction: &'static str,
    relation: String,
    typed: bool,
    origin: String,
    ended: bool,
    line: Option<usize>,
}

impl Basis<'_> {
    /// The connections of each lead that has some. None while there is no graph to read.
    pub fn connections(&self, leads: &[String]) -> Result<Option<HashMap<String, Connected>>, Reason> {
        if !self.graph.enabled {
            return Ok(None);
        }
        let mut seeds: Vec<String> = Vec::new();
        for lead in leads {
            if !seeds.contains(lead) {
                seeds.push(lead.clone());
            }
        }
        let recalled = |path: &str| self.pages.recalled(path);
        let reach = graph::Reach::read(self.reader, self.graph, self.units, self.today, seeds.clone(), recalled)?;
        let mut neighbours: Vec<Neighbour> = reach
            .edges(self.graph)
            .map(|edge| Neighbour {
                seed: edge.tie.seed.to_owned(),
                place: (edge.source.to_owned(), edge.rowid),
                other: edge.tie.other.to_owned(),
                direction: edge.tie.direction,
                relation: edge.tie.relation.to_owned(),
                typed: edge.tie.typed,
                origin: edge.origin.to_owned(),
                ended: edge.ended,
                line: edge.line,
            })
            .collect();
        let mut found: HashMap<String, Connected> = HashMap::new();
        for seed in &seeds {
            for direction in ["outbound", "inbound"] {
                let mut named = self.by_name(seed, direction)?;
                if named.len() > self.rules.by_name {
                    named.truncate(self.rules.by_name);
                    found.entry(seed.clone()).or_default().truncated = true;
                }
                neighbours.append(&mut named);
            }
        }
        neighbours.sort_by(|one, next| one.place.cmp(&next.place));
        for (seed, ranked) in self.ranked(neighbours) {
            let connected = found.entry(seed).or_default();
            connected.omitted = ranked.len().saturating_sub(self.rules.per_lead);
            connected.listed = ranked.into_iter().take(self.rules.per_lead).collect();
        }
        Ok(Some(found))
    }

    /// Each lead's connections, best first: of the edges to one page, the best speaks for it, and its reason also quotes
    /// the other units that link the page.
    fn ranked(&self, neighbours: Vec<Neighbour>) -> HashMap<String, Vec<Connection>> {
        // A plain link beside a relation that has ended is the mention that the relation stands in.
        let ended: HashSet<(String, String)> = neighbours
            .iter()
            .filter(|edge| edge.ended && edge.typed)
            .map(|edge| (edge.seed.clone(), edge.other.clone()))
            .collect();
        let mut best: HashMap<(String, String), ((i64, bool, usize), Connection)> = HashMap::new();
        let mut rows: HashMap<(String, String, bool), BTreeMap<(i64, usize), Row>> = HashMap::new();
        for (at, edge) in neighbours.into_iter().enumerate() {
            let Some(carrier) = self.carriers.get(&edge.other).filter(|_| edge.other != edge.seed) else { continue };
            let pair = (edge.seed, edge.other);
            if !edge.typed && ended.contains(&pair) {
                continue;
            }
            let rank = self.rules.rank(&edge.relation, edge.direction, edge.ended, carrier.collection);
            let state = carrier.status.trim_matches(space).to_lowercase();
            let key = (rank, !self.rules.open.contains(&state), at);
            if let Some(line) = edge.line {
                let row = Row { relation: edge.relation.clone(), direction: edge.direction, line };
                rows.entry((pair.0.clone(), pair.1.clone(), edge.ended)).or_default().insert((rank, at), row);
            }
            if best.get(&pair).is_some_and(|(known, _)| *known <= key) {
                continue;
            }
            let connection = Connection {
                relation: edge.relation,
                direction: edge.direction,
                origin: edge.origin,
                path: pair.1.clone(),
                reference: carrier.reference.clone(),
                title: carrier.title.clone(),
                rank,
                ended: edge.ended,
                row: edge.line,
                more: Vec::new(),
            };
            best.insert(pair, (key, connection));
        }
        let mut leads: HashMap<String, BTreeMap<(i64, bool, usize), Connection>> = HashMap::new();
        for ((seed, other), (key, mut connection)) in best {
            if let Some(line) = connection.row {
                let held = rows.remove(&(seed.clone(), other, connection.ended)).unwrap_or_default();
                for row in held.into_values() {
                    let own = (row.relation.as_str(), row.direction, row.line)
                        == (connection.relation.as_str(), connection.direction, line);
                    if !own && !connection.more.contains(&row) {
                        connection.more.push(row);
                    }
                }
            }
            leads.entry(seed).or_default().insert(key, connection);
        }
        leads.into_iter().map(|(seed, ranked)| (seed, ranked.into_values().collect())).collect()
    }

    /// The first edges that the graph made from a name in a page's text, with one more than a lead's read takes when
    /// there are more (`_seek_admitted`).
    fn by_name(&self, seed: &str, direction: &'static str) -> Result<Vec<Neighbour>, Reason> {
        // The index of these edges serves an equality with a literal alone.
        let [origin] = self.graph.derived_origins.as_slice() else { return Err(Reason::PageUnported) };
        if !origin.bytes().all(|byte| byte.is_ascii_lowercase() || byte == b'_') {
            return Err(Reason::PageUnported);
        }
        let (column, far, key) = match direction {
            "outbound" => ("source_path", "dst_key", seed.to_owned()),
            _ => ("dst_page_key", "src_key", format!("file:{seed}")),
        };
        let statement = |index: &str| {
            format!(
                "SELECT d.source_path, d.rowid, n.path, d.relation_type, d.registry_status, \
                 coalesce(json_type(d.metadata, '$.history') = 'true', 0) \
                 FROM graph_edges d {index} LEFT JOIN graph_nodes n ON n.node_key = d.{far} \
                 WHERE d.{column} = ?1 AND d.origin = '{origin}' AND (d.source_path, d.rowid) > (?2, ?3) \
                 ORDER BY d.source_path, d.rowid LIMIT {SEEK}"
            )
        };
        let (indexed, plain) = (statement("INDEXED BY idx_graph_name_mentions"), statement(""));
        let conn: &Store = self.reader.conn;
        let mut after = (String::new(), 0);
        let mut found: Vec<Neighbour> = Vec::new();
        loop {
            // A store that an older build set up can lack the index.
            let prepared = match direction {
                "inbound" => conn.prepare_cached(&indexed).or_else(|_| conn.prepare_cached(&plain)),
                _ => conn.prepare_cached(&plain),
            };
            let rows: Vec<Mention> = prepared
                .and_then(|mut statement| {
                    let rows = statement.query_map((&key, &after.0, after.1), |row| {
                        Ok(Mention {
                            place: (row.get(0)?, row.get(1)?),
                            other: row.get(2)?,
                            relation: row.get::<_, Option<String>>(3)?.unwrap_or_default(),
                            status: row.get::<_, Option<String>>(4)?.unwrap_or_default(),
                            ended: row.get(5)?,
                        })
                    })?;
                    rows.collect()
                })
                .map_err(self.reader.fail(Reason::StoreError))?;
            let last = rows.len() < SEEK;
            for Mention { place, other, relation, status, ended } in rows {
                after = place.clone();
                let Some(other) = other.filter(|other| other != seed && self.carriers.contains_key(other)) else {
                    continue;
                };
                if !self.pages.recalled(&other)? {
                    continue;
                }
                // The meaning of such an edge is decided when it is read, by the page that holds it.
                if status == self.graph.candidate {
                    return Err(Reason::PageUnported);
                }
                let (typed, origin) = (self.graph.typed(&relation), origin.clone());
                found.push(Neighbour {
                    seed: seed.to_owned(),
                    place,
                    other,
                    direction,
                    relation,
                    typed,
                    origin,
                    ended,
                    line: None,
                });
                if found.len() > self.rules.by_name {
                    return Ok(found);
                }
            }
            if last {
                return Ok(found);
            }
        }
    }
}

/// How many edges one read of `by_name` takes.
const SEEK: usize = 64;

struct Mention {
    place: (String, i64),
    other: Option<String>,
    relation: String,
    status: String,
    ended: bool,
}

impl Rules {
    fn rank(&self, relation: &str, direction: &str, ended: bool, collection: bool) -> i64 {
        if ended {
            return self.ended;
        }
        let rank = match relation {
            "" => &self.unnamed,
            key => self.ranks.get(key).unwrap_or(&self.unknown),
        };
        (if direction == "inbound" { rank.inbound } else { rank.outbound })[usize::from(collection)]
    }
}

/// The reasons of the links that leads list (`_connection_why`). Each is made when the packet first tries the link.
pub struct Reasons<'a> {
    basis: &'a Basis<'a>,
    leads: HashSet<String>,
    links: Links<'a>,
    /// What each link's text names, and the pages' texts, that are read so far.
    named: HashMap<String, Named>,
    bodies: HashMap<String, Rc<str>>,
}

/// Which of the `relations:` rows of a page's units `Reasons::line` reads: that of one line alone, all, or none.
#[derive(Clone, Copy)]
enum Rows {
    One(usize),
    Read,
    Left,
}

#[derive(Clone)]
enum Named {
    Page(Rc<Page>),
    Nothing,
    /// One of these pages, or none.
    Unsure(Rc<[String]>),
}

impl<'a> Reasons<'a> {
    pub fn new(basis: &'a Basis<'a>, leads: &[String]) -> Result<Reasons<'a>, Reason> {
        Ok(Reasons {
            basis,
            leads: leads.iter().cloned().collect(),
            links: Links::new(basis.reader, basis.pages.silence()?, basis.pages.behind()?, basis.pages.passages).with_files(),
            named: HashMap::new(),
            bodies: HashMap::new(),
        })
    }

    /// `relation (direction): words`: the line of the page that holds the link, or else the first paragraph of the page
    /// that the link leads to. Beside it the paths of the other pages that the words name: the reply shows them, so the
    /// door decides their release too.
    pub fn of(&mut self, lead: &str, connection: &Connection) -> Result<(String, Vec<String>), Reason> {
        let Connection { relation, direction, path, row, more, .. } = connection;
        let ends = |direction: &str| if direction == "outbound" { (lead, path.as_str()) } else { (path.as_str(), lead) };
        let (author, other) = ends(direction);
        let (mut mark, mut words, mut named) = match row {
            Some(row) => self.quoted(author, other, relation, Rows::One(*row))?,
            None => Default::default(),
        };
        if words.is_empty() {
            // Another unit's row would speak for another relation.
            let rows = if row.is_some() { Rows::Left } else { Rows::Read };
            (mark, words, named) = self.quoted(author, other, relation, rows)?;
        }
        if words.is_empty() {
            mark.clear();
            let body = self.body(path)?;
            words = lede(&body, self.basis.rules.lede);
            if words.contains("[[") {
                (words, named) = if self.shows(&words)? { self.displayed(&words)? } else { Default::default() };
            }
            if words.contains("[[") {
                words.clear();
            }
        }
        if words.is_empty() {
            return Ok((format!("{relation} ({direction})"), Vec::new()));
        }
        let Rules { separator, units, unit_least, between, most, .. } = self.basis.rules;
        let head = format!("{relation} ({direction}){separator}");
        let mut parts = vec![(format!("{head}{mark}"), words)];
        for row in more {
            let (author, other) = ends(row.direction);
            let (mark, words, others) = self.quoted(author, other, &row.relation, Rows::One(row.line))?;
            if words.is_empty() || parts.iter().any(|(_, known)| *known == words) {
                continue;
            }
            named.extend(others);
            let label = match (row.direction == *direction, row.relation == *relation) {
                (false, _) => format!("{} ({}){separator}", row.relation, row.direction),
                (true, false) => format!("{}{separator}", row.relation),
                (true, true) => String::new(),
            };
            parts.push((label + &mark, words));
        }
        let size = |text: &str| text.chars().count();
        let room = |parts: &[(String, String)]| {
            let taken = parts.iter().map(|(prefix, _)| size(prefix)).sum::<usize>() + size(between) * (parts.len() - 1);
            most.checked_sub(taken)
        };
        while parts.len() > 1 && (parts.len() > *units || room(&parts).unwrap_or(0) < unit_least * parts.len()) {
            parts.pop();
        }
        if let [(prefix, _)] = parts.as_mut_slice() {
            *prefix = head;
        }
        let mut left = room(&parts).ok_or(Reason::PageUnported)?;
        // The shortest first, so that what it leaves goes to the others.
        let mut order: Vec<usize> = (0..parts.len()).collect();
        order.sort_by_key(|at| size(&parts[*at].1));
        let mut shares = vec![0; parts.len()];
        for (done, at) in order.into_iter().enumerate() {
            shares[at] = size(&parts[at].1).min(left / (parts.len() - done));
            left -= shares[at];
        }
        named.retain(|page| page != lead && page != path);
        let said = parts.iter().zip(shares).map(|((prefix, words), share)| format!("{prefix}{}", cut(words, share)));
        Ok((said.collect::<Vec<_>>().join(between.as_str()), named))
    }

    /// What `author` says where it links `other`: which statement says it of which, the words, and the pages that they
    /// name.
    fn quoted(
        &mut self,
        author: &str,
        other: &str,
        relation: &str,
        rows: Rows,
    ) -> Result<(String, String, Vec<String>), Reason> {
        let body = self.body(author)?;
        let Some((line, mark)) = self.line(&body, other, rows)? else { return Ok(Default::default()) };
        let (words, named) = self.said(&line, relation)?;
        Ok((mark, words, named))
    }

    fn body(&mut self, path: &str) -> Result<Rc<str>, Reason> {
        if let Some(known) = self.bodies.get(path) {
            return Ok(known.clone());
        }
        let body: Rc<str> = self.basis.pages.body(path)?.0.into();
        self.bodies.insert(path.to_owned(), body.clone());
        Ok(body)
    }

    /// Whether the caller's catalogue holds the page.
    fn seen(&self, path: &str) -> bool {
        self.leads.contains(path) || self.basis.carriers.contains_key(path)
    }

    /// `_connection_context`: the first line that links `other`, unless it links a page that the catalogue lacks. For the
    /// `relations:` row of a unit, the unit's own first paragraph, with the ids of the two statements (`_Quote.mark`).
    fn line<'b>(&mut self, body: &'b str, other: &str, rows: Rows) -> Result<Option<(Cow<'b, str>, String)>, Reason> {
        let shown = masked(body);
        let only = match rows {
            Rows::One(number) => match line_start(body, number) {
                Some(start) => Some(start),
                None => return Ok(None),
            },
            _ => None,
        };
        let mut past = 0;
        for (start, end, _) in links(&shown) {
            // The line of this link is read.
            if start < past {
                continue;
            }
            let from = body[..start].rfind('\n').map_or(0, |at| at + 1);
            past = body[end..].find('\n').map_or(body.len(), |at| end + at);
            if only.is_some_and(|only| only != from) {
                continue;
            }
            let line = &body[from..past];
            let (mut hit, mut withheld, mut unsure) = (false, false, false);
            let shown = masked(line);
            // The parts of the other page that the line links.
            let mut linked: Vec<&str> = Vec::new();
            for (_, _, target) in links(&shown) {
                match self.named(target)? {
                    Named::Page(page) if page.path == other => {
                        hit = true;
                        let of = target.split_once('#').map_or("", |(_, of)| of.trim_matches(space).trim_start_matches('^'));
                        if !of.is_empty() && !linked.contains(&of) {
                            linked.push(of);
                        }
                    }
                    Named::Page(page) => withheld |= !self.seen(&page.path),
                    Named::Nothing => {}
                    Named::Unsure(pages) if pages.iter().any(|page| page == other) => return Err(Reason::PageUnported),
                    Named::Unsure(pages) => unsure |= pages.iter().any(|page| !self.seen(page)),
                }
            }
            if !hit {
                continue;
            }
            let held = words_beside_a_link(body, start).map_err(|_| Reason::PageUnported)?;
            if held.is_some() && matches!(rows, Rows::Left) {
                continue;
            }
            if unsure && !withheld {
                return Err(Reason::PageUnported);
            }
            if withheld {
                return Ok(None);
            }
            let Some((words, unit)) = held else { return Ok(Some((Cow::Borrowed(line), String::new()))) };
            let of = if linked.is_empty() { String::new() } else { format!("\u{2192}{}", linked.join(",")) };
            let mark = if unit.is_empty() && of.is_empty() { of } else { format!("[{unit}{of}] ") };
            return Ok(self.shows(&words)?.then_some((Cow::Owned(words), mark)));
        }
        Ok(None)
    }

    /// What a line says beside its links and its relation, and the pages that it names. Nothing when it says no more than
    /// they do.
    fn said(&mut self, line: &str, relation: &str) -> Result<(String, Vec<String>), Reason> {
        if bare(line) {
            return Ok(Default::default());
        }
        let line = &line[marker(line)?..];
        let left = unlinked(line);
        if left.is_empty() || same(&left, relation)? {
            return Ok(Default::default());
        }
        let (mut prose, named) = self.displayed(line)?;
        for mark in ['.', ',', ';', ':', '!', '?'] {
            prose = prose.replace(&format!(" {mark}"), &mark.to_string());
        }
        // A link in a code span keeps its target.
        Ok(if prose.contains("[[") { Default::default() } else { (prose, named) })
    }

    /// `_links_released`: whether every link names a page that the catalogue holds, or none.
    fn shows(&mut self, text: &str) -> Result<bool, Reason> {
        for (_, _, target) in links(&masked(text)) {
            match self.named(target)? {
                Named::Page(page) if !self.seen(&page.path) => return Ok(false),
                Named::Unsure(_) => return Err(Reason::PageUnported),
                _ => {}
            }
        }
        Ok(true)
    }

    /// `link_display_prose` with its space collapsed: each link as the title of its page, or else the last part of its
    /// target. Beside it the paths of those pages.
    fn displayed(&mut self, text: &str) -> Result<(String, Vec<String>), Reason> {
        let mut shown = String::new();
        let mut named = Vec::new();
        let mut past = 0;
        for (start, end, target) in links(&masked(text)) {
            shown.push_str(&text[past..start]);
            let title = match self.named(target)? {
                Named::Page(page) => {
                    named.push(page.path.clone());
                    page.title.clone().filter(|title| !title.is_empty())
                }
                Named::Nothing => None,
                Named::Unsure(_) => return Err(Reason::PageUnported),
            };
            match title {
                Some(title) => shown.push_str(&title),
                None => {
                    let page = part(target).trim_end_matches(space);
                    shown.push_str(page.rsplit('/').next().unwrap_or(page));
                }
            }
            past = end;
        }
        shown.push_str(&text[past..]);
        Ok((collapsed(shown.split(space)), named))
    }

    fn named(&mut self, target: &str) -> Result<Named, Reason> {
        if let Some(known) = self.named.get(target) {
            return Ok(known.clone());
        }
        let named = match self.links.resolve(part(target))? {
            Found::One(page) => Named::Page(Rc::new(page)),
            Found::Nothing => Named::Nothing,
            Found::Unsure(pages) if pages.is_empty() => Named::Nothing,
            Found::Unsure(pages) => Named::Unsure(pages.into()),
        };
        self.named.insert(target.to_owned(), named.clone());
        Ok(named)
    }
}

/// The page part of a link's target.
fn part(target: &str) -> &str {
    let target = target.trim_matches(space);
    target.split_once('#').map_or(target, |(page, _)| page)
}

/// The words with one space between them.
fn collapsed<'t>(words: impl Iterator<Item = &'t str>) -> String {
    words.filter(|word| !word.is_empty()).collect::<Vec<_>>().join(" ")
}

/// The words that fit in `room` characters, whole unless the first one alone does not fit.
fn cut(words: &str, room: usize) -> &str {
    let at = |count: usize| words.char_indices().nth(count).map_or(words.len(), |(at, _)| at);
    if at(room) == words.len() {
        return words;
    }
    match words[..at(room + 1)].rfind(' ') {
        Some(end) if end > 0 => &words[..end],
        _ => &words[..at(room)],
    }
}

/// `stripped.casefold().rstrip(":") == relation.casefold()`.
fn same(text: &str, relation: &str) -> Result<bool, Reason> {
    let relation = fold::casefold(relation).ok_or(Reason::PageUnported)?;
    match fold::casefold(text) {
        Some(text) => Ok(text.trim_end_matches(':') == relation),
        // Text that this build cannot fold is no ASCII text.
        None if relation.is_ascii() => Ok(false),
        None => Err(Reason::PageUnported),
    }
}

/// `working_set_index.lede`: the first paragraph that is no heading.
fn lede(body: &str, most: usize) -> String {
    for block in body.split("\n\n") {
        let text = collapsed(block.split(breaks).map(|line| line.trim_matches(space)));
        if text.is_empty() || text.starts_with('#') || text.starts_with("---") {
            continue;
        }
        let bullet = text.starts_with("- ") || text.starts_with("* ");
        let text = if bullet { text.trim_start_matches(['-', '*', ' ']).trim_matches(space) } else { &text };
        if !text.is_empty() {
            return text.chars().take(most).collect();
        }
    }
    String::new()
}

/// The links of a text whose code is blanked: where each starts and ends, and its target.
fn links(masked: &str) -> impl Iterator<Item = (usize, usize, &str)> {
    let mut at = 0;
    std::iter::from_fn(move || loop {
        let open = at + masked[at..].find("[[")?;
        match link(&masked[open..]) {
            Some((target, _, length)) => {
                at = open + length;
                return Some((open, at, target));
            }
            None => at = open + 1,
        }
    })
}

/// `vault._mask_code_spans`: a text with its code blanked, in which every other character keeps its place.
fn masked(text: &str) -> Cow<'_, str> {
    if !text.contains('`') && !text.contains("~~~") {
        return Cow::Borrowed(text);
    }
    let mut out = String::with_capacity(text.len());
    let blank = |out: &mut String, code: &str| {
        out.extend(code.chars().flat_map(|c| std::iter::repeat_n(if c == '\n' { '\n' } else { ' ' }, c.len_utf8())));
    };
    let mut fence: Option<(char, usize)> = None;
    for line in text.split_inclusive('\n') {
        let inner = line.trim_start_matches(' ');
        let run =
            |mark| if line.len() - inner.len() > 3 { 0 } else { inner.chars().take_while(|c| *c == mark).count() };
        match fence {
            Some((mark, length)) => {
                let marks = run(mark);
                if marks >= length && inner[marks..].trim_matches(space).is_empty() {
                    fence = None;
                }
                blank(&mut out, line);
            }
            None => match ['`', '~'].into_iter().map(|mark| (mark, run(mark))).find(|(_, marks)| *marks >= 3) {
                Some(opened) => {
                    fence = Some(opened);
                    blank(&mut out, line);
                }
                None => out.push_str(line),
            },
        }
    }
    // The spans of code within a line. A run of marks closes with as many of the next run as it has itself.
    let fenced = std::mem::take(&mut out);
    let mut rest = fenced.as_str();
    while let Some(open) = rest.find('`') {
        let marks = |from: usize| rest[from..].len() - rest[from..].trim_start_matches('`').len();
        let code = open + marks(open);
        let Some(close) = rest[code..].find(['`', '\n']).map(|at| code + at).filter(|at| rest[*at..].starts_with('`'))
        else {
            out.push_str(&rest[..code]);
            rest = &rest[code..];
            continue;
        };
        let length = (code - open).min(marks(close));
        out.push_str(&rest[..code - length]);
        blank(&mut out, &rest[code - length..close + length]);
        rest = &rest[close + length..];
    }
    out.push_str(rest);
    Cow::Owned(out)
}

/// Whether the line is a relation and its link alone (`markdown_relations._LEGACY_RE` and `_CANONICAL_RE`).
fn bare(line: &str) -> bool {
    let Some(line) = line.trim_start_matches(space).strip_prefix(['-', '*', '+']) else { return false };
    let relation = line.trim_start_matches(space);
    if relation.len() == line.len() {
        return false;
    }
    // The letters that `re.IGNORECASE` counts as Latin ones too.
    let letter = |c: char| c.is_ascii_alphabetic() || matches!(c, '\u{130}' | '\u{131}' | '\u{17f}' | '\u{212a}');
    let end = relation
        .find(|c: char| !letter(c) && !c.is_ascii_digit() && !matches!(c, '_' | '.' | '-'))
        .unwrap_or(relation.len());
    if !relation.starts_with(letter) || !(2..=81).contains(&relation[..end].chars().count()) {
        return false;
    }
    let after = relation[end..].trim_start_matches(space);
    let after = after.strip_prefix(':').unwrap_or(after);
    let blank = |c: char| c == ' ' || c == '\t';
    let target = after.trim_start_matches(blank);
    if !relation[..relation.len() - target.len()].ends_with(blank) {
        return false;
    }
    let Some(target) = target.strip_prefix("[[") else { return false };
    match target.find([']', '\n']) {
        Some(end) if end > 0 && target[end..].starts_with("]]") => target[end + 2..].trim_matches(space).is_empty(),
        _ => false,
    }
}

/// `markdown_relations.bullet_marker_length`: the bytes before the words of a list item, 0 for another line. A line
/// whose item holds another block than a paragraph or a list refuses.
fn marker(line: &str) -> Result<usize, Reason> {
    let mut rest = line;
    let mut listed = false;
    loop {
        let inner = rest.trim_start_matches(' ');
        let indent = rest.len() - inner.len();
        // Code by its indent.
        if indent > 3 || inner.starts_with('\t') {
            return Ok(0);
        }
        match item(inner) {
            Some(length) => {
                let after = &inner[length..];
                let words = after.trim_start_matches([' ', '\t']);
                if after[..after.len() - words.len()].contains('\t') {
                    return Err(Reason::PageUnported);
                }
                if words.is_empty() || after.len() - words.len() > 4 {
                    return Ok(0);
                }
                (rest, listed) = (words, true);
            }
            None if !listed => return Ok(0),
            None => break,
        }
    }
    let heading = rest.trim_start_matches('#');
    // `[label]:` defines a link, and its item then holds no words.
    let label = rest.strip_prefix('[').and_then(|rest| Some(&rest[rest.find(['[', ']', '\\'])?..]));
    let block = rest.starts_with(['>', '<'])
        || rest.starts_with("```")
        || rest.starts_with("~~~")
        || (heading.len() < rest.len() && (heading.is_empty() || heading.starts_with([' ', '\t'])))
        || label.is_some_and(|end| end.starts_with("]:") || end.starts_with('\\'));
    if block {
        return Err(Reason::PageUnported);
    }
    let words = rest.trim_matches(space);
    Ok(if words.is_empty() { 0 } else { line.find(words).unwrap_or(0) })
}

/// The length of a list item's marker that starts the text, when space or nothing follows it.
fn item(text: &str) -> Option<usize> {
    let digits = text.len() - text.trim_start_matches(|c: char| c.is_ascii_digit()).len();
    let length = match digits {
        0 => usize::from(text.starts_with(['-', '*', '+'])),
        1..=9 if text[digits..].starts_with(['.', ')']) => digits + 1,
        _ => 0,
    };
    (length > 0 && (text.len() == length || text[length..].starts_with([' ', '\t']))).then_some(length)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A link in code names no page, and a blank of another length moves the line that a reason quotes.
    #[test]
    fn code_is_blanked_in_place() {
        for text in ["a `[[b]]` c", "```\n[[b]]\n```\n[[c]]", "õ ``x ` y`` [[c]]", "~~~\n[[b]]", "    ```\n[[b]]"] {
            assert_eq!(masked(text).len(), text.len(), "{text}");
        }
        assert_eq!(masked("a `[[b]]` c"), format!("a {} c", " ".repeat(7)));
        let targets = |text: &str| links(&masked(text)).map(|(.., target)| target.to_owned()).collect::<Vec<_>>();
        assert_eq!(targets("```\n[[b]]\n``\n```  \n[[c]]"), ["c"]);
        assert_eq!(targets("```\n[[b]]"), Vec::<String>::new());
        assert_eq!(targets("    ```\n[[b]]"), ["b"]);
        assert_eq!(targets("``[[b]]` [[c]]`"), ["c"]);
        assert_eq!(targets("[[a|b]] [[[c]] [[]] [[d]"), ["a", "[c"]);
    }

    /// A bullet that repeats its relation gives no reason. The relation is folded as in the worker.
    #[test]
    fn a_relation_is_the_same_in_any_case() {
        assert_eq!(same("Schlie\u{df}t aus::", "SCHLIESST AUS"), Ok(true));
        assert_eq!(same("\u{17f}upports", "supports"), Ok(true));
        assert_eq!(same("Cafe\u{301}", "caf\u{e9}"), Ok(false));
        assert_eq!(same("\u{13a0}", "supports"), Ok(false));
        assert_eq!(same("\u{13a0}", "m\u{fc}de"), Err(Reason::PageUnported));
    }

    /// A reason that starts with the marker of its bullet, or that loses its first word.
    #[test]
    fn a_marker_ends_where_the_words_start() {
        let cases = [
            ("- about [[a]]", Ok(2)),
            ("   12. about [[a]]", Ok(7)),
            ("about [[a]]", Ok(0)),
            ("    - about [[a]]", Ok(0)),
            ("- - about [[a]]", Ok(4)),
            ("-     about [[a]]", Ok(0)),
            ("-about [[a]]", Ok(0)),
            ("- [ ] about [[a]]", Ok(2)),
            ("- [[a]]: about", Ok(2)),
            ("\t- about [[a]]", Ok(0)),
            ("- [a]: [[b]]", Err(Reason::PageUnported)),
            ("- > about [[a]]", Err(Reason::PageUnported)),
            ("- # about [[a]]", Err(Reason::PageUnported)),
        ];
        for (line, length) in cases {
            assert_eq!(marker(line), length, "{line}");
        }
    }

    /// A relation without words of its own is quoted as if it had some.
    #[test]
    fn a_relation_alone_says_nothing_more() {
        for line in ["- supports [[a]]", "  * Supports: [[a|b]]  ", "- moors_to \t[[a [b]]"] {
            assert!(bare(line), "{line}");
        }
        for line in
            ["- supports [[a]] in part", "- it supports [[a]]", "supports [[a]]", "- supports[[a]]", "- s [[a]]"]
        {
            assert!(!bare(line), "{line}");
        }
    }

    /// A reason cut inside a word, or a first paragraph taken from a heading.
    #[test]
    fn words_are_cut_whole_and_the_first_paragraph_is_prose() {
        assert_eq!(cut("one two three", 13), "one two three");
        assert_eq!(cut("one two three", 8), "one two");
        assert_eq!(cut("one two three", 7), "one two");
        assert_eq!(cut("õnnelik", 3), "õnn");
        assert_eq!(lede("# Title\n\n---\n\n- one\n  two\n\nthree", 240), "one two");
        assert_eq!(lede("\n\n#a", 240), "");
    }
}
