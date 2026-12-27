//! The share of generic relations among those that writers added lately (`relation_census.generic_share_review`).
//!
//! Python reads the activity logs by a Markdown parser. The logs that Evermatter writes need few of its rules: where a
//! line needs another one, the call goes back.

use std::collections::{HashMap, HashSet};

use serde::Deserialize;
use serde_json::Value;

use crate::json::J;
use crate::protocol::Reason;
use crate::read;
use crate::search;
use crate::sha256;

use super::super::corpus::Corpus;
use super::super::finding::{Finding, Outcome};

pub const CATEGORY: &str = "relation_generic_share";

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    /// The log, the folder of its archives, and the start and the end of an archive's name.
    log: String,
    archives: String,
    archive: (String, String),
    /// The first word after a fence that opens a record, and the version that it has.
    record: String,
    version: i64,
    /// The time over which edges count: its text, and its two ends in microseconds.
    window: String,
    days: i64,
    from: i64,
    to: i64,
    /// The share that asks for a review, as Python writes it in JSON and as a percentage.
    target: String,
    percent: String,
    source: String,
    unit: String,
    limitation: String,
    identity_limitation: String,
    /// The classes of an edge's two ends of which one is an entity.
    classes: HashSet<String>,
    /// The tier of a page that nothing reads, and what a path of the governance's own files holds.
    excluded: String,
    governance: String,
    path: String,
    fix: String,
}

#[derive(Debug, PartialEq)]
struct Entry {
    path: String,
    record: Option<Value>,
}

struct Event {
    at: i64,
    record: Value,
}

pub fn check(corpus: &Corpus, config: &Config) -> Result<Outcome, Reason> {
    let search = corpus.search.ok_or(Reason::BadFrame)?;
    search::whole(corpus.reader, search)?;
    if !search.graph.enabled {
        return Err(Reason::GraphBehind);
    }
    let admitted = admitted(corpus, config)?;
    let logs = logs(corpus, config)?;
    let (mut read, mut unreadable, mut observed, mut unknown_time, mut uninstrumented) = (0, 0, 0, 0, 0);
    let mut events: Vec<(String, Event)> = Vec::new();
    let mut places: HashMap<String, usize> = HashMap::new();
    for (path, body) in logs {
        corpus.counted.borrow_mut().push(path.clone());
        let Ok(text) = String::from_utf8(body) else {
            unreadable += 1;
            continue;
        };
        read += 1;
        for Entry { path: title, record } in entries(&text, config)? {
            corpus.live()?;
            let managed = &corpus.reader.state.vault.managed_prefix;
            let mut legacy = format!("{}.md", title.strip_suffix(".md").unwrap_or(&title));
            if !admitted.contains_key(&legacy) {
                legacy = format!("{managed}{legacy}");
            }
            let path = match record.as_ref().map(|record| record.get("path")) {
                None | Some(None) => legacy,
                Some(Some(Value::String(path))) => path.clone(),
                Some(Some(_)) => continue,
            };
            let known = admitted.get(&path).copied();
            if !known.unwrap_or_else(|| !format!("/{path}").contains(&config.governance) && !corpus.loader.silence.covers(&path)) {
                continue;
            }
            let at = match record.as_ref().and_then(|record| record.get("server_at")) {
                None | Some(Value::Null | Value::Bool(_) | Value::Number(_)) => None,
                Some(Value::String(at)) => Some(instant(at).ok_or(Reason::PageUnported)?),
                Some(_) => None,
            };
            let (Some(at), Some(record)) = (at, record) else {
                unknown_time += 1;
                uninstrumented += 1;
                continue;
            };
            let within = (config.from..=config.to).contains(&at);
            observed += i64::from(within);
            if !whole(&record) {
                uninstrumented += i64::from(within);
                continue;
            }
            let id = record["operation_id"].as_str().unwrap_or_default().to_owned();
            match places.get(&id) {
                Some(place) if at >= events[*place].1.at => {}
                Some(place) => events[*place].1 = Event { at, record },
                None => {
                    places.insert(id.clone(), events.len());
                    events.push((id, Event { at, record }));
                }
            }
        }
    }
    events.retain(|(_, event)| (config.from..=config.to).contains(&event.at));
    let edges = |event: &Event| event.record["added_edges"].as_array().cloned().unwrap_or_default();
    let recorded: Vec<Value> = events.iter().flat_map(|(_, event)| edges(event)).collect();
    let unknown: i64 = events.iter().map(|(_, event)| unavailable(&event.record).unwrap_or(0)).sum();
    let end = |edge: &Value, name: &str| edge[name].as_str().unwrap_or_default().to_owned();
    for edge in &recorded {
        for path in [end(edge, "source_path"), end(edge, "target_path")] {
            if admitted.contains_key(&path) {
                corpus.counted.borrow_mut().push(path);
            }
        }
    }
    let inside = |path: String| admitted.get(&path) == Some(&true);
    let shown: Vec<&Value> =
        recorded.iter().filter(|edge| inside(end(edge, "source_path")) && inside(end(edge, "target_path"))).collect();
    let some = |count: usize| if events.is_empty() { J::Null } else { J::Int(count as i64) };
    let coverage = vec![
        ("status", J::str(if events.is_empty() { "unavailable" } else { "partial" })),
        ("numerator", J::Int(events.len() as i64)),
        ("denominator", J::Int(observed + unknown_time)),
        ("unit", J::str(config.unit.as_str())),
        ("live_log_present", J::Bool(true)),
        ("files_read", J::Int(read)),
        ("files_unreadable", J::Int(unreadable)),
        ("uninstrumented_entries", J::Int(uninstrumented)),
        ("unknown_server_time_entries", J::Int(unknown_time)),
        ("unlogged_operations", J::Null),
        ("window_complete", J::Bool(false)),
        ("limitation", J::str(config.limitation.as_str())),
        ("identity_unavailable_facts", J::Int(unknown)),
        ("identity_limitation", J::str(config.identity_limitation.as_str())),
        ("admitted_endpoint_edges", some(shown.len())),
        ("recorded_edges", some(recorded.len())),
    ];
    let touching: Vec<&&Value> = shown
        .iter()
        .filter(|edge| edge["endpoint_class"].as_str().is_some_and(|class| config.classes.contains(class)))
        .collect();
    let known: Vec<bool> = touching.iter().filter_map(|edge| edge["generic"].as_bool()).collect();
    let numerator = known.iter().filter(|generic| **generic).count() as i64;
    let denominator = known.len() as i64;
    let target: f64 = config.target.parse().map_err(|_| Reason::BadFrame)?;
    let whole = J::obj(coverage.clone());
    let mut findings = Vec::new();
    if denominator > 0 && numerator as f64 > target * denominator as f64 {
        let target = J::from_compact(&config.target).ok_or(Reason::BadFrame)?;
        let counts = [J::Int(numerator), J::Int(denominator), target.clone(), J::Int(config.days), whole.clone()];
        let mut classified = coverage;
        classified.push(("classified_edges", J::Int(denominator)));
        classified.push(("cohort_edges", J::Int(touching.len() as i64)));
        let share: f64 = format!("{:.4}", numerator as f64 / denominator as f64).parse().map_err(|_| Reason::StoreError)?;
        let measurement = J::obj([
            ("numerator", J::Int(numerator)),
            ("denominator", J::Int(denominator)),
            ("share", J::Float(share)),
            ("window", J::from_compact(&config.window).ok_or(Reason::BadFrame)?),
            ("source", J::str(config.source.as_str())),
            ("coverage", J::obj(classified)),
            ("available", J::Bool(true)),
        ]);
        findings.push(Finding {
            category: CATEGORY,
            severity: "info",
            path: config.path.clone(),
            detail: format!(
                "Recorded edges that touch an entity: {numerator}/{denominator} generic over {} days; review target {}%. \
                 Coverage: partial.",
                config.days, config.percent,
            ),
            proposed_fix: Some(config.fix.clone()),
            paths: Vec::new(),
            meta: Some(J::obj([
                ("signal_version", J::str(&sha256::hex_digest(spaced(&J::Arr(counts.to_vec())).as_bytes())[..16])),
                ("measurement", measurement),
                ("target", target),
            ])),
            decided_by: Vec::new(),
        });
    }
    Ok(Outcome { findings, coverage: vec![(CATEGORY, whole)], metadata: Vec::new() })
}

/// `json.dumps(value, sort_keys=True)` of a value whose texts are plain.
fn spaced(value: &J) -> String {
    match value {
        J::Obj(entries) => {
            let mut entries: Vec<_> = entries.iter().collect();
            entries.sort_by(|left, right| left.0.cmp(&right.0));
            let entries: Vec<String> = entries.iter().map(|(name, item)| format!("\"{name}\": {}", spaced(item))).collect();
            format!("{{{}}}", entries.join(", "))
        }
        J::Arr(items) => format!("[{}]", items.iter().map(spaced).collect::<Vec<_>>().join(", ")),
        plain => {
            let mut out = String::new();
            plain.write_compact(&mut out, true);
            out
        }
    }
}

/// The pages of the graph, and whether the census counts them.
fn admitted(corpus: &Corpus, config: &Config) -> Result<HashMap<String, bool>, Reason> {
    let lost = corpus.reader.fail(Reason::GraphBehind);
    let mut query =
        corpus.reader.conn.prepare_cached("SELECT path, access_tier FROM graph_nodes WHERE kind = 'file'").map_err(&lost)?;
    let mut rows = query.query([]).map_err(&lost)?;
    let mut pages = HashMap::new();
    while let Some(row) = rows.next().map_err(&lost)? {
        corpus.live()?;
        let (path, tier): (String, Option<String>) = (row.get(0).map_err(&lost)?, row.get(1).map_err(&lost)?);
        let counts = tier.as_deref() != Some(config.excluded.as_str())
            && !format!("/{path}").contains(&config.governance)
            && !corpus.loader.silence.covers(&path);
        pages.insert(path, counts);
    }
    Ok(pages)
}

/// The log and its archives, by path (`vault._operation_log_paths`).
fn logs(corpus: &Corpus, config: &Config) -> Result<Vec<(String, Vec<u8>)>, Reason> {
    let failed = corpus.reader.fail(Reason::StoreError);
    let mut query = corpus
        .reader
        .conn
        // "0" is the character behind "/".
        .prepare_cached("SELECT path, body FROM store_pages WHERE path = ?1 OR (path >= ?2 || '/' AND path < ?2 || '0') ORDER BY path <> ?1, path")
        .map_err(&failed)?;
    let rows = query
        .query_map([&config.log, &config.archives], |row| Ok((row.get::<_, String>(0)?, row.get::<_, Vec<u8>>(1)?)))
        .and_then(|rows| rows.collect::<rusqlite::Result<Vec<_>>>())
        .map_err(&failed)?;
    if rows.first().is_none_or(|(path, _)| *path != config.log) {
        return Err(Reason::PageUnported);
    }
    let prefix = format!("{}/", config.archives);
    let (start, end) = &config.archive;
    let archive = |path: &str| {
        path.strip_prefix(&prefix).is_some_and(|name| !name.contains('/') && name.len() >= start.len() + end.len() && name.starts_with(start) && name.ends_with(end))
    };
    Ok(rows.into_iter().filter(|(path, _)| *path == config.log || archive(path)).collect())
}

/// `vault._operation_log_entries`.
fn entries(text: &str, config: &Config) -> Result<Vec<Entry>, Reason> {
    let unported = Err(Reason::PageUnported);
    if text.contains(['\r', '\0']) {
        return unported;
    }
    let mut found: Vec<Entry> = Vec::new();
    // Whether the last heading began an entry, and whether a line of text stands right above.
    let (mut open, mut above) = (false, false);
    let mut lines = text.split('\n');
    while let Some(line) = lines.next() {
        let start = line.trim_start_matches([' ', '\t']);
        let shift = &line[..line.len() - start.len()];
        // Code, or a part of a list.
        let inside = shift.contains('\t') || shift.len() > 3;
        if start.is_empty() || inside {
            above = above && !start.is_empty();
            continue;
        }
        let run = |mark: char| start.len() - start.trim_start_matches(mark).len();
        let (hashes, ticks, waves) = (run('#'), run('`'), run('~'));
        let fence = ticks.max(waves);
        let rule = start.trim_end_matches([' ', '\t']);
        // A line below a text that makes a heading of it, and the start of raw HTML.
        if (above && !rule.is_empty() && rule.chars().all(|c| c == '-')) || start.starts_with('<') {
            return unported;
        }
        above = true;
        if (1..=6).contains(&hashes) && start[hashes..].chars().next().is_none_or(|c| c == ' ' || c == '\t') {
            if !shift.is_empty() {
                return unported;
            }
            above = false;
            if hashes != 2 {
                continue;
            }
            let title = read::py_strip(&start[2..]);
            if title.ends_with('#') {
                return unported;
            }
            let entry = title.strip_prefix('[').and_then(|title| title.split_once("] ")).and_then(|(_, rest)| rest.split_once(" | "));
            open = entry.is_some();
            found.extend(entry.map(|(_, path)| Entry { path: path.to_owned(), record: None }));
        } else if fence >= 3 {
            let info = &start[fence..];
            if !shift.is_empty() || info.contains('`') || info.contains(['\\', '&']) {
                return unported;
            }
            above = false;
            let mark = if ticks > 0 { '`' } else { '~' };
            let mut content = String::new();
            loop {
                let Some(line) = lines.next() else { return unported };
                let inner = line.trim_start_matches(' ');
                let length = inner.len() - inner.trim_start_matches(mark).len();
                if line.len() - inner.len() < 4 && length >= fence && inner[length..].trim_matches([' ', '\t']).is_empty() {
                    break;
                }
                content.push_str(line);
                content.push('\n');
            }
            if open && info == config.record {
                let record: Value = serde_json::from_str(&content).map_err(|_| Reason::PageUnported)?;
                if record.get("version").and_then(Value::as_i64) != Some(config.version) {
                    return unported;
                }
                found.last_mut().ok_or(Reason::PageUnported)?.record = Some(record);
            }
        }
    }
    Ok(found)
}

fn unavailable(record: &Value) -> Option<i64> {
    match record.get("identity_coverage") {
        None => Some(0),
        Some(coverage) => match coverage.as_object()?.get("unavailable_facts") {
            None => Some(0),
            Some(count) => count.as_i64().filter(|count| *count >= 0),
        },
    }
}

/// Whether a record has every field of its version.
fn whole(record: &Value) -> bool {
    let edge = |edge: &Value| {
        ["identity", "source", "target", "source_path", "target_path"].iter().all(|name| edge.get(name).is_some_and(Value::is_string))
            && edge.get("generic").is_none_or(|generic| generic.is_boolean() || generic.is_null())
            && edge.get("reason_recorded").is_some_and(Value::is_boolean)
    };
    record.get("operation_id").and_then(Value::as_str).is_some_and(|id| !id.is_empty())
        && record.get("after_hash").is_some_and(Value::is_string)
        && record.get("added_edges").and_then(Value::as_array).is_some_and(|edges| edges.iter().all(edge))
        && unavailable(record).is_some()
}

/// The microseconds of a time as the service writes it, in UTC. None for every other form.
fn instant(text: &str) -> Option<i64> {
    let text = text.strip_suffix("+00:00").or_else(|| text.strip_suffix('Z'))?;
    let bytes = text.as_bytes();
    let shape = |(at, byte): (usize, &u8)| match at {
        4 | 7 => *byte == b'-',
        10 => *byte == b'T',
        13 | 16 => *byte == b':',
        19 => *byte == b'.',
        _ => byte.is_ascii_digit(),
    };
    if !matches!(bytes.len(), 19 | 26) || !bytes.iter().enumerate().all(shape) {
        return None;
    }
    let number = |from: usize, to: usize| text[from..to].parse::<i64>().ok();
    let (year, month, day) = search::calendar_day(&text[..10])?;
    let (hour, minute, second) = (number(11, 13)?, number(14, 16)?, number(17, 19)?);
    if hour > 23 || minute > 59 || second > 59 {
        return None;
    }
    // The days since 1970, by the calendar whose year begins in March.
    let (year, month, day) = (i64::from(year), i64::from(month), i64::from(day));
    let years = if month > 2 { year } else { year - 1 };
    let days = 365 * years + years / 4 - years / 100 + years / 400 + (153 * ((month + 9) % 12) + 2) / 5 + day - 719_469;
    let micros = if bytes.len() == 26 { number(20, 26)? } else { 0 };
    Some((((days * 24 + hour) * 60 + minute) * 60 + second) * 1_000_000 + micros)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_time_is_counted_from_1970() {
        assert_eq!(instant("1970-01-01T00:00:00+00:00"), Some(0));
        assert_eq!(instant("2000-03-01T00:00:00.000001Z"), Some(951_868_800_000_001));
        assert_eq!(instant("2024-02-29T23:59:59+00:00"), Some(1_709_251_199_000_000));
        for other in ["2024-02-30T00:00:00Z", "2024-02-29", "2024-02-29T00:00:00", "2024-02-29 00:00:00Z", "2024-02-29T00:00:00+01:00"] {
            assert_eq!(instant(other), None, "{other}");
        }
    }
}
