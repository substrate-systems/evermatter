//! The catalogue rows of a page and of its units: `lexstore.page_rows` and `write_page_rows`.

use super::inputs::Lane;
use super::media;
use super::page::{Page, UNDATED};
use super::parse::strict_fields;
use super::pyjson::{dumps, SORTED, UNICODE, UNICODE_COMPACT};
use super::rows::{Cell, Row};
use super::temporal;
use super::tokens::{dominant_script, Tokenizer};
use super::unicode::{casefold, lower, nfc, strip};
use super::units::{registry_label, summary, Unit, GOVERNED_KEYS};
use super::value::V;
use super::yaml_dump::safe_dump;
use super::{Derived, Refusal};
use crate::json::J;
use crate::sha256::hex_digest;

/// The rows of a page that has text. A page that recall policy keeps out has none.
pub fn rows(page: &Page, mtime_ns: i64, tokens: &mut Tokenizer) -> Derived<Vec<Row>> {
    if !page.has_catalogue_rows() {
        return Ok(Vec::new());
    }
    let reading = page.reading;
    let updated = Some(page.updated()?).filter(|day| !day.is_empty()).unwrap_or_else(|| UNDATED.to_owned());
    let view = view(page)?;
    let title_lower = lower(&page.title);
    let body_lower = lower(strip(&reading.prose));
    let terms = media::picture_terms(page)?.map(|terms| format!("\n{terms}")).unwrap_or_default();
    let stems = tokens.stems(&format!("{} {}{terms}", page.title, reading.prose));
    let payload = payload(page)?;
    let (payload_hash, source_url) = payload.unzip();
    let semantics = reading.semantics.as_ref();
    let structure = semantics.map(|found| structure(page, found)).transpose()?.map(|facts| dumps(&J::Obj(facts), SORTED));

    let mut cells: Vec<(&'static str, Cell)> = vec![
        ("path", page.path.into()),
        ("title", page.title.as_str().into()),
        ("mtime_ns", mtime_ns.into()),
        ("updated", updated.as_str().into()),
        ("in_kb", page.place.in_kb.into()),
        ("in_vault", page.place.in_vault.into()),
        ("is_nav", is_navigation(page.path).into()),
        ("emitted_parent_path", page.text_field("parent_media")?.map(|path| path + ".md").into()),
    ];
    cells.extend(eligibility(&view));
    cells.extend([
        ("eligibility_view_json", Cell::Text(view_json(page, &view)?)),
        ("content_hash", page.source_hash.as_str().into()),
        ("ranking_json", ranking(page, &title_lower, &body_lower, stems.as_deref())?.into()),
        ("payload_hash", payload_hash.into()),
        ("source_url", source_url.flatten().into()),
        ("structure_json", structure.into()),
    ]);
    let mut rows = empty_page(page.path, cells, Some(&page.title));
    let text = |column, value: String| [("path", page.path.into()), (column, Cell::Text(value))];
    let terms = semantics.and_then(|found| found.mention_terms.clone()).unwrap_or_default();
    rows.extend([
        Row::new("fts", text("stemmed", stems.unwrap_or_default())),
        Row::new("name_mention_fts", text("terms", terms)),
        Row::new("title_fts", text("stemmed", tokens.stemmed(&page.title))),
        Row::new(
            "tri",
            [("path", page.path.into()), ("title_lower", title_lower.into()), ("body_lower", body_lower.into())],
        ),
    ]);
    for (ordinal, unit) in semantics.iter().flat_map(|found| &found.units.units).enumerate() {
        rows.extend(unit_rows(page, ordinal, unit, &updated, tokens)?);
    }
    Ok(rows)
}

/// The rows of a page whose bytes are no text: it is known by its path alone.
pub fn unreadable(path: &str, place: &super::inputs::Place, mtime_ns: i64) -> Vec<Row> {
    if !place.has_catalogue_rows() {
        return Vec::new();
    }
    let cells = vec![
        ("path", path.into()),
        ("mtime_ns", mtime_ns.into()),
        ("updated", UNDATED.into()),
        ("in_kb", place.in_kb.into()),
        ("in_vault", place.in_vault.into()),
        ("is_nav", is_navigation(path).into()),
    ];
    let mut rows = empty_page(path, cells, None);
    let empty = |column| [("path", path.into()), (column, "".into())];
    rows.extend([
        Row::new("fts", empty("stemmed")),
        Row::new("name_mention_fts", empty("terms")),
        Row::new("title_fts", empty("stemmed")),
        Row::new("tri", [("path", path.into()), ("title_lower", "".into()), ("body_lower", "".into())]),
    ]);
    rows
}

fn empty_page(path: &str, cells: Vec<(&'static str, Cell)>, title: Option<&str>) -> Vec<Row> {
    let path_key = path.strip_suffix(".md").unwrap_or(path);
    let title_key = title.map(|title| lower(strip(&nfc(title)))).filter(|key| !key.is_empty());
    vec![
        Row { table: "pages", cells },
        Row::new(
            "wikilink_keys",
            [
                ("path", path.into()),
                ("path_key", path_key.into()),
                ("stem_key", path_key.rsplit('/').next().unwrap_or(path_key).into()),
                ("title_key", title_key.into()),
            ],
        ),
    ]
}

/// `_NAV_BASENAMES`.
fn is_navigation(path: &str) -> bool {
    matches!(lower(path.rsplit('/').next().unwrap_or(path)).as_str(), "index.md" | "log.md")
}

/// `structured_filters.page_view`, in its key order and without the keys that no row takes.
fn view(page: &Page) -> Derived<Vec<(&'static str, V)>> {
    let file_kind = file_kind(page)?;
    let capture = media::capture(page, &file_kind)?;
    let mut out = vec![("file_type", V::Str(file_kind))];
    for (field, axis) in [
        ("status", "status"),
        ("type", "type"),
        ("tags", "tags"),
        ("speakers", "speakers"),
        ("source_type", "source_kind"),
        ("domain", "domain"),
    ] {
        if let Some(value) = page.field(field) {
            out.push((axis, value.clone()));
        }
    }
    if let (Some(_), Some(implied), false) =
        (&page.skill, &page.inputs.note_types.skill, page.field("type").is_some_and(V::truthy))
    {
        match out.iter_mut().find(|(axis, _)| *axis == "type") {
            Some(declared) => declared.1 = V::str(implied),
            None => out.push(("type", V::str(implied))),
        }
    }
    if page.field("project").or(page.field("projects")).is_some() {
        out.push(("project", V::Seq(page.projects()?.into_iter().map(V::Str).collect())));
    }
    if let Some(recorded) = page.field("updated").or_else(|| page.field("captured")) {
        out.push((
            "updated",
            match temporal::parse(Some(recorded))? {
                Some(moment) => moment.instant.map_or(V::Date(moment.day), V::DateTime),
                None => recorded.clone(),
            },
        ));
    }
    out.extend(capture);
    Ok(out)
}

/// `ParsedPage.file_kind_under`.
fn file_kind(page: &Page) -> Derived<String> {
    let note_type = page.text_field("type")?;
    let is_export = page.field("source_type").and_then(V::as_str) == Some("dataset-export")
        && page.field("data_file").is_some_and(V::truthy)
        && note_type.as_deref().is_some_and(|name| page.inputs.note_types.is_captured_source(name));
    if note_type.as_deref() == Some("dataset") || is_export {
        return Ok(page.text_field("format")?.map_or_else(|| "dataset".to_owned(), |format| lower(&format)));
    }
    Ok(page.text_field("media_type")?.map_or_else(|| "note".to_owned(), |kind| lower(&kind)))
}

fn folded(value: &str) -> String {
    casefold(strip(value))
}

fn verbatim(value: &str) -> String {
    value.to_owned()
}

fn eligibility(view: &[(&'static str, V)]) -> Vec<(&'static str, Cell)> {
    let get = |axis: &str| view.iter().find(|(name, _)| *name == axis).map(|(_, value)| value);
    let mut out = Vec::new();
    let scalars: [(&str, &'static str, &'static str, fn(&str) -> String); 6] = [
        ("type", "page_type", "page_type_json", folded),
        ("status", "status", "status_json", folded),
        ("file_type", "file_type", "file_type_json", folded),
        ("source_kind", "source_kind", "source_kind_json", verbatim),
        ("domain", "domain", "domain_json", verbatim),
        ("capture_date_source", "capture_date_source", "capture_date_source_json", folded),
    ];
    for (axis, column, members, canonical) in scalars {
        let value = get(axis);
        out.push((column, value.and_then(V::as_str).map(canonical).into()));
        out.push((
            members,
            match value {
                Some(V::Str(name)) => Some(J::Arr(vec![J::Str(canonical(name))])),
                value => value.map(|value| members_of(value, canonical)),
            }
            .map(|members| dumps(&members, UNICODE))
            .into(),
        ));
    }
    let project = |value: &str| strip(value).to_owned();
    out.push(("projects_json", get("project").map(|value| dumps(&members_of(value, project), UNICODE)).into()));
    for (axis, column) in [("tags", "tags_json"), ("speakers", "speakers_json")] {
        out.push((column, get(axis).map(|value| dumps(&members_of(value, casefold), UNICODE)).into()));
    }
    for (axis, day, members) in
        [("updated", "updated_day", "updated_json"), ("capture_date", "capture_day", "capture_date_json")]
    {
        out.push((day, get(axis).and_then(iso_day).into()));
        out.push((members, get(axis).map(day_members).into()));
    }
    for axis in ["capture_lat", "capture_lon"] {
        out.push((axis, get(axis).and_then(V::as_float).into()));
    }
    out
}

/// The comparable members of a list; a value that is no list has none.
fn members_of(value: &V, canonical: impl Fn(&str) -> String) -> J {
    J::Arr(match value {
        V::Seq(items) => items.iter().filter_map(V::as_str).map(|item| J::Str(canonical(item))).collect(),
        _ => Vec::new(),
    })
}

fn iso_day(value: &V) -> Option<String> {
    match value {
        V::Date(day) => Some(day.iso()),
        V::DateTime(moment) => Some(moment.date.iso()),
        _ => None,
    }
}

fn day_members(value: &V) -> String {
    let days = match value {
        V::Seq(items) => items.iter().filter_map(iso_day).collect(),
        value => Vec::from_iter(iso_day(value)),
    };
    dumps(&J::Arr(days.into_iter().map(J::Str).collect()), UNICODE)
}

/// `_encode_filter_value`.
fn encoded(value: &V, is_member: bool) -> J {
    let pair = |kind: &str, value: J| J::Arr(vec![J::str(kind), value]);
    match value {
        V::DateTime(moment) => pair("datetime", J::Str(moment.iso('T'))),
        V::Date(day) => pair("date", J::Str(day.iso())),
        V::Seq(items) if !is_member => pair("list", J::Arr(items.iter().map(|item| encoded(item, true)).collect())),
        V::Null => pair("scalar", J::Null),
        V::Str(text) => pair("scalar", J::str(text)),
        V::Bool(value) => pair("scalar", J::Bool(*value)),
        V::Int(value) => pair("scalar", J::Int(*value)),
        V::Float(value) => pair("scalar", J::Float(*value)),
        V::Seq(_) | V::Map(_) => pair("unsupported", J::Obj(Vec::new())),
    }
}

fn view_json(page: &Page, view: &[(&'static str, V)]) -> Derived<String> {
    let view = view.iter().map(|(axis, value)| ((*axis).to_owned(), encoded(value, false))).collect();
    let view = J::obj([
        ("view", J::Obj(view)),
        ("media_file", optional(page.text_field("evidence_file")?)),
        ("frame_ts", frame_time(page)?),
    ]);
    Ok(dumps(&view, UNICODE_COMPACT))
}

pub fn optional(text: Option<String>) -> J {
    text.map_or(J::Null, J::Str)
}

fn frame_time(page: &Page) -> Derived<J> {
    match page.field("frame_ts") {
        None | Some(V::Null | V::Date(_) | V::DateTime(_) | V::Seq(_) | V::Map(_)) => Ok(J::Null),
        Some(V::Float(seconds)) => Ok(J::Float(*seconds)),
        Some(V::Int(seconds)) => Ok(J::Float(*seconds as f64)),
        Some(V::Bool(_) | V::Str(_)) => Err(Refusal("a frame time that is no number")),
    }
}

/// `semantic_index.structural_frontmatter`, as its YAML.
fn structural_yaml(page: &Page, fields: &V) -> Derived<String> {
    let V::Map(entries) = fields else { return Err(Refusal("fields that are no mapping")) };
    let kept = |key: &V| key.as_str().is_some_and(|key| page.inputs.structural_fields.contains(key));
    safe_dump(&V::Map(entries.iter().filter(|(key, _)| kept(key)).cloned().collect()))
}

/// `_ranking_metadata_json`.
fn ranking(page: &Page, title_lower: &str, body_lower: &str, stems: Option<&str>) -> Derived<String> {
    let mut stems: Vec<&str> = stems.map(|stems| stems.split(' ').collect()).unwrap_or_default();
    stems.sort_unstable();
    stems.dedup();
    let script = dominant_script(&format!("{} {}", page.title, page.reading.prose));
    let superseded_by = match page.field("superseded_by") {
        Some(V::Seq(items)) => items.iter().map(|item| item.text().map(J::Str)).collect::<Derived<_>>()?,
        Some(value) if value.truthy() => vec![J::Str(value.text()?)],
        _ => Vec::new(),
    };
    let payload = J::obj([
        ("page_type", optional(page.text_field("type")?)),
        ("updated", J::Str(page.updated()?)),
        ("media_type", optional(page.text_field("media_type")?)),
        ("parent_media", optional(page.text_field("parent_media")?)),
        ("media_file", optional(page.text_field("evidence_file")?)),
        ("frame_ts", frame_time(page)?),
        ("title_norm", J::str(title_lower)),
        ("body_norm", J::str(body_lower)),
        ("stem_set", J::Arr(stems.into_iter().map(J::str).collect())),
        ("letter_script", script.map_or(J::Null, J::str)),
        ("outbound_targets", J::Arr(page.reading.links.iter().map(|link| J::str(&link.target)).collect())),
        ("title", J::str(&page.title)),
        ("superseded_by", J::Arr(superseded_by)),
        ("part_of", J::Null),
        ("frontmatter_yaml", J::Str(structural_yaml(page, &page.reading.fields)?)),
    ]);
    Ok(dumps(&payload, UNICODE_COMPACT))
}

/// `semantic_index.structural_metadata`.
pub fn structure(page: &Page, found: &super::parse::Semantics) -> Derived<Vec<(String, J)>> {
    let spans = |spans: &[(usize, usize)]| {
        J::Arr(spans.iter().map(|&(start, end)| J::Arr(vec![J::Int(start as i64), J::Int(end as i64)])).collect())
    };
    let facts = [
        ("structure", summary(&found.units)),
        ("frontmatter_yaml", J::Str(structural_yaml(page, page.reading.stored_fields())?)),
        ("parent_ref", optional(page.parent_ref())),
        ("parent_generation", J::Str(page.generation())),
        ("parent_source_hash", J::str(&page.source_hash)),
        ("parser_version", J::Int(page.inputs.versions.parser)),
        ("structural_complete", J::Bool(true)),
        ("source_body_start", J::Int(page.reading.body_start as i64)),
        (
            "prose_carriers",
            J::obj([
                ("format", J::Int(1)),
                ("body_length", J::Int(page.reading.body_length as i64)),
                ("owned", spans(&found.carriers.owned)),
                ("withheld", spans(&found.carriers.reserved)),
            ]),
        ),
    ];
    Ok(facts.map(|(name, value)| (name.to_owned(), value)).into())
}

fn unit_rows(page: &Page, ordinal: usize, unit: &Unit, updated: &str, tokens: &mut Tokenizer) -> Derived<Vec<Row>> {
    let (category_raw, category_key) = &unit.categories[0];
    let tags = J::Arr(unit.tags.iter().map(J::str).collect());
    let verdict = unit.metadata.get("verdict").and_then(|raw| page.inputs.verdicts.get(&label(raw)));
    let check_by = super::units::calendar_date(unit.metadata.get("check_by")).map(V::Date);
    let mut rows = vec![Row {
        table: "semantic_units",
        cells: vec![
            ("record_type", "structural_occurrence".into()),
            ("unit_ref", unit.key.as_str().into()),
            ("parent_path", page.path.into()),
            ("parent_ref", page.stored_parent_ref().into()),
            ("parent_generation", page.generation().into()),
            ("parent_source_hash", page.source_hash.as_str().into()),
            ("parser_version", page.inputs.versions.parser.into()),
            ("form", unit.form.name().into()),
            ("category_raw", category_raw.as_str().into()),
            ("category_key", category_key.as_str().into()),
            ("category", registry_label(category_raw).into()),
            ("kind", unit.kind.as_str().into()),
            ("content", unit.content.as_str().into()),
            ("tags_json", dumps(&tags, UNICODE_COMPACT).into()),
            ("context", unit.context.as_deref().into()),
            ("unit_source_hash", unit.source_hash.as_str().into()),
            ("anchor", unit.anchor.as_deref().into()),
            ("line", unit.span.line.into()),
            ("end_line", unit.span.end_line.into()),
            ("fingerprint", Cell::Null),
            ("source_order", ordinal.into()),
            ("updated", updated.into()),
            ("in_kb", page.place.in_kb.into()),
            ("in_vault", page.place.in_vault.into()),
            ("verdict", verdict.map(|verdict| folded(verdict)).into()),
            ("check_by_day", check_by.as_ref().and_then(iso_day).into()),
            ("check_by_json", check_by.as_ref().map(day_members).into()),
            (
                "tags_canonical_json",
                dumps(&J::Arr(unit.tags.iter().map(|tag| J::Str(casefold(tag))).collect()), UNICODE).into(),
            ),
        ],
    }];
    let owned = |table, column, value: Cell| {
        Row::new(table, [("parent_path", page.path.into()), ("occurrence_key", unit.key.as_str().into()), (column, value)])
    };
    rows.push(Row::new(
        "unit_fts",
        [
            ("parent_path", page.path.into()),
            ("unit_ref", unit.key.as_str().into()),
            ("stemmed", tokens.stemmed(&unit.content).into()),
        ],
    ));
    for key in GOVERNED_KEYS.into_iter().filter(|key| unit.metadata.get(key).is_some()) {
        rows.push(owned("unit_row_keys", "row_key", key.into()));
    }
    for (position, (raw, _)) in unit.categories.iter().enumerate().skip(1) {
        let mut row = owned("unit_categories", "category_key", registry_label(raw).into());
        row.cells.push(("position", position.into()));
        rows.push(row);
    }
    Ok(rows)
}

/// `semantic_labels.fold`.
fn label(raw: &str) -> String {
    casefold(&super::unicode::nfkc(strip(raw)))
}

/// `duplicates.derive_page_payload`: the hash of what a kept original holds, and the address it came from.
fn payload(page: &Page) -> Derived<Option<(String, Option<String>)>> {
    let Some(lane) = page.place.lane.filter(|_| lower(page.path).ends_with(".md")) else { return Ok(None) };
    let text = &page.reading.stored;
    let Some((fields, body)) = strict_fields(text)? else { return Ok(None) };
    let status = V::text_if_truthy(fields.get("status"))?.unwrap_or_default();
    if casefold(&status) == "superseded" {
        return Ok(None);
    }
    let (artifact, digest, url) = match (lane, fields.get("governance_companion")) {
        (Lane::Evidence, Some(holder)) => (holder.get("artifact_path"), holder.get("artifact_sha256"), None),
        (Lane::Sources, _) if fields.has("episode") => return Ok(None),
        _ => {
            let url = fields.get("url").and_then(V::as_str).filter(|_| lane == Lane::Sources);
            (fields.get("evidence_file"), fields.get("binary_sha256"), url)
        }
    };
    let source_url = url.map(canonical_url).transpose()?.flatten();
    let missing = |value: Option<&V>| value.is_none_or(|value| *value == V::Null);
    if lane == Lane::Sources && missing(artifact) && missing(digest) {
        let captured = if fields.has("original_sha256") { fenced_capture(text) } else { stored_text(body) };
        return Ok(captured.map(|captured| (hex_digest(captured.as_bytes()), source_url)));
    }
    let digest = digest.and_then(V::as_str).filter(|digest| {
        digest.len() == 64 && digest.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
    });
    let is_held = artifact.and_then(V::as_str).is_some_and(|path| !path.is_empty());
    Ok(digest.filter(|_| is_held).map(|digest| (digest.to_owned(), source_url)))
}

const CAPTURE_HEADING: &str = "## Capture";

fn stored_text(body: &str) -> Option<&str> {
    let marker = format!("\n{CAPTURE_HEADING}\n");
    body.find(&marker).map(|at| strip(&body[at + marker.len()..]))
}

/// `source_coverage.fenced_capture`.
fn fenced_capture(page: &str) -> Option<&str> {
    let head = page.strip_suffix('\n')?;
    let above = head.trim_end_matches('`');
    let fence = &head[above.len()..];
    let above = above.strip_suffix('\n').filter(|_| fence.len() >= 3)?;
    let opening = format!("\n{CAPTURE_HEADING}\n\n{fence}\n");
    let text = above.rfind(&opening).map(|at| &above[at + opening.len()..])?;
    let longest = text.split(|c| c != '`').map(str::len).max().unwrap_or(0);
    (fence.len() == 3.max(longest + 1)).then_some(text)
}

/// `duplicates.canonical_url` of a plain address; Python's other readings of a host are refused.
fn canonical_url(url: &str) -> Derived<Option<String>> {
    let url = strip(url);
    let Some((scheme, rest)) = url.split_once(':') else { return Ok(None) };
    let is_scheme = scheme.starts_with(|c: char| c.is_ascii_alphabetic())
        && scheme.chars().all(|c| c.is_ascii_alphanumeric() || matches!(c, '+' | '-' | '.'));
    let Some(rest) = rest.strip_prefix("//").filter(|_| is_scheme) else { return Ok(None) };
    let end = rest.find(['/', '?', '#']).unwrap_or(rest.len());
    let (netloc, tail) = rest.split_at(end);
    let tail = tail.split('#').next().unwrap_or(tail);
    let (user, host) = netloc.rsplit_once('@').map_or((None, netloc), |(user, host)| (Some(user), host));
    if url.contains(|c: char| c.is_ascii_control()) || netloc.contains(['[', ']']) || !netloc.is_ascii() {
        return Err(Refusal("an unusual address"));
    }
    let (host, port) = host.split_once(':').map_or((host, ""), |(host, port)| (host, port));
    if host.is_empty() {
        return Ok(None);
    }
    let port = match port {
        "" => None,
        port if port.bytes().all(|b| b.is_ascii_digit()) => match port.parse::<u32>() {
            Ok(port) if port <= 65535 => Some(port),
            _ => return Ok(None),
        },
        _ => return Ok(None),
    };
    let scheme = scheme.to_ascii_lowercase();
    let standard = match scheme.as_str() {
        "https" => Some(443),
        "http" => Some(80),
        _ => None,
    };
    let user = user.filter(|user| !user.is_empty()).map(|user| format!("{user}@")).unwrap_or_default();
    let port = port.filter(|_| port != standard).map(|port| format!(":{port}")).unwrap_or_default();
    // An empty query is dropped with its mark.
    let tail = tail.strip_suffix('?').filter(|path| !path.contains('?')).unwrap_or(tail);
    let slash = if tail.is_empty() || tail.starts_with('/') || tail.starts_with('?') { "" } else { "/" };
    Ok(Some(format!("{scheme}://{user}{}{port}{slash}{tail}", host.to_ascii_lowercase())))
}
