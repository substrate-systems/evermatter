//! What a page says of the original that it stands for: the medium, the capture, and the words that a model read there.

use std::borrow::Cow;
use std::collections::BTreeSet;

use serde::Deserialize;

use super::markdown::Span;
use super::page::Page;
use super::temporal::{self, Date, Iso};
use super::unicode::{casefold, is_digit, is_space, lower, nfc, strip};
use super::value::V;
use super::{readings, Derived, Refusal};
use crate::fold::heading_at;

pub const EXTRACTED: &str = "## Extracted text";
const UNSURE_WORDS: &str = "\n<!-- exomem:sidecar-low-confidence-ocr -->\n";
const ARTIFACT: &str = "\n<!-- exomem:sidecar-artifact -->\n";
const PRESERVED_NOTES: &str = "\n<!-- exomem:sidecar-preserved-notes -->\n";
const UNMARKED_NOTES: &str = "\n## Preserved notes\n";
/// `ocr_facts._NOTICE_OPENING` and `PAGE_NOTICE`: what Python writes for a reading that was stopped before its end.
const NOTICE_OPENING: &str = "[This text is incomplete: ";
const PAGE_NOTICE: &str =
    "[The reading of this page was stopped before its end, so some or all of its text is missing.]";
const FRAMES: &str = ".frames";
const MAPPING_FIELDS: [&str; 3] = ["imported_from", "import_collection", "collection_path"];
const MONTHS: [&str; 12] = [
    "January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November",
    "December",
];

/// What Python's media registries say of each kind.
#[derive(Deserialize)]
pub struct Rules {
    /// `picture_terms.PICTURE_KIND`.
    pub picture: String,
    /// The kinds whose text a model writes.
    pub read_by_model: BTreeSet<String>,
    /// The kinds that have a day of capture.
    pub captured: BTreeSet<String>,
    pub day_sources: DaySources,
    /// The folders that hold originals, case-folded.
    pub artifact_trees: BTreeSet<String>,
}

/// `capture_dates.source_for`: how a page says that its day of capture was found.
#[derive(Deserialize)]
pub struct DaySources {
    pub file_metadata: String,
    pub saved_name: String,
    pub captured_field: String,
}

/// `membership.inheritance_edge` of a scene frame: the page of the video whose frames folder holds this page.
pub fn video_page(path: &str, fields: &V) -> Derived<Option<String>> {
    let Some(video) = V::text_if_truthy(fields.get("parent_media"))? else { return Ok(None) };
    let named = video.split('/').filter(|part| !matches!(*part, "" | ".")).collect::<Vec<_>>().join("/");
    let folder = path.rsplit_once('/').and_then(|(folder, _)| folder.strip_suffix(FRAMES));
    if named.is_empty() || video.starts_with('/') || folder != Some(named.as_str()) {
        return Ok(None);
    }
    if named != video {
        return Err(Refusal("a frame that spells the path of its video in another way"));
    }
    Ok(Some(format!("{video}.md")))
}

/// `find_types.searched_media_body`: the body without the words that a model was unsure of, with those that a reader
/// corrected in it, and without the lines that say that a reading was stopped.
pub fn searched<'a>(body: &'a str, fields: &V) -> Derived<Cow<'a, str>> {
    let is_read = fields.get("media_type").is_some_and(V::truthy) || fields.has("ocr_confidence");
    let mut searched = Cow::Borrowed(body);
    if is_read || fields.has("reading_units") {
        searched = readings::searched(if is_read { without_unsure_words(body) } else { searched }, fields)?;
    }
    // Last, because the readings count their places in the text with these lines.
    if ["media_type", "part_of", "extracted_by"].into_iter().any(|field| fields.has(field)) {
        searched = without_notices(searched);
    }
    Ok(searched)
}

/// `ocr_facts.without_notices`.
fn without_notices(text: Cow<'_, str>) -> Cow<'_, str> {
    if !text.contains(NOTICE_OPENING) && !text.contains(PAGE_NOTICE) {
        return text;
    }
    let is_notice = |line: &str| line == PAGE_NOTICE || (line.starts_with(NOTICE_OPENING) && line.ends_with(']'));
    Cow::Owned(text.split('\n').filter(|line| !is_notice(line)).collect::<Vec<_>>().join("\n"))
}

/// `preserve.without_low_confidence_ocr`.
fn without_unsure_words(body: &str) -> Cow<'_, str> {
    if !body.contains(UNSURE_WORDS.trim_matches('\n')) {
        return Cow::Borrowed(body);
    }
    let Some(start) = heading_at(body, EXTRACTED).map(|at| at + EXTRACTED.len()) else { return Cow::Borrowed(body) };
    let (end, _) = extraction_end(body, start);
    match unsure_words(body, start, end) {
        Some(at) => Cow::Owned(format!("{}{}", &body[..at], body[end..].trim_start_matches('\n'))),
        None => Cow::Borrowed(body),
    }
}

/// `preserve._low_confidence_start`: where the unsure words begin in the extraction from `start` to `end`.
fn unsure_words(text: &str, start: usize, end: usize) -> Option<usize> {
    text[start..text.len().min(end + 1)].rfind(UNSURE_WORDS).map(|at| start + at + 1)
}

/// `preserve.extracted_text_bounds`: the text that a model read and was sure of.
pub fn extracted_bounds(text: &str) -> Option<Span> {
    let start = heading_at(text, EXTRACTED)? + EXTRACTED.len();
    let (end, _) = extraction_end(text, start);
    let raw = &text[start..unsure_words(text, start, end).unwrap_or(end)];
    let start = start + raw.len() - raw.trim_start_matches(is_space).len();
    Some((start, start + strip(raw).len()))
}

/// `preserve._extraction_end`: where the extracted text that starts at `start` ends, and whether only a title that
/// proves no owner ends it.
fn extraction_end(text: &str, start: usize) -> (usize, bool) {
    let rest = &text[start..];
    if let Some(at) = rest.rfind(PRESERVED_NOTES).max(rest.rfind(ARTIFACT)) {
        return (start + at, false);
    }
    if let Some(at) = rest.match_indices("\n## Artifact\n\n").map(|(at, _)| at).find(|at| is_artifact(&rest[at + 1..])) {
        return (start + at, false);
    }
    rest.find(UNMARKED_NOTES).map_or((text.len(), false), |at| (start + at, true))
}

/// `_LEGACY_ARTIFACT_BLOCK_RE`: whether nothing but an artifact block is left.
fn is_artifact(text: &str) -> bool {
    let named = || -> Option<&str> {
        let (name, rest) = text.strip_prefix("## Artifact\n\n- Original filename: `")?.split_once('`')?;
        let rest = rest.strip_prefix("\n- SHA-256: `").filter(|_| !name.is_empty() && !name.contains('\n'))?;
        let (digest, rest) = rest.split_at_checked(64)?;
        let is_digest = digest.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b));
        rest.strip_prefix('`').filter(|_| is_digest)
    };
    named().is_some_and(|rest| {
        let sized = rest.strip_prefix("\n- Bytes: ").map(|size| size.strip_suffix('\n').unwrap_or(size));
        matches!(rest, "" | "\n") || sized.is_some_and(|size| !size.is_empty() && size.chars().all(is_digit))
    })
}

/// `name_mentions.media_text_spans`: where a model wrote the text, which is no author's prose.
pub fn machine_text(text: &str, fields: &V, read_by_model: &BTreeSet<String>) -> Option<Span> {
    fields.get("media_type").and_then(V::as_str).filter(|kind| read_by_model.contains(*kind))?;
    let start = heading_at(text, EXTRACTED)? + EXTRACTED.len();
    let (end, is_unowned) = extraction_end(text, start);
    let (start, end) =
        if is_unowned && !strip(&text[start..end]).is_empty() { (0, text.len()) } else { (start, end) };
    let characters = |to: usize| text[..to].chars().count();
    (end > start).then(|| (characters(start), characters(end)))
}

/// `originals.bound_path`: the one original that the page's companion fields name.
pub fn bound_path(fields: &V) -> Option<&str> {
    let mut named = [fields.get("evidence_file"), fields.get("data_file"), nested_path(fields, "governance_companion")]
        .into_iter()
        .flatten();
    let first = named.next()?.as_str()?;
    named.all(|other| other.as_str() == Some(first)).then_some(first)
}

pub fn nested_path<'a>(fields: &'a V, block: &str) -> Option<&'a V> {
    fields.get(block).and_then(|block| block.get("artifact_path"))
}

/// The members that `structured_filters.page_view` gives a page with a day or a place of capture.
pub fn capture(page: &Page, file_kind: &str) -> Derived<Vec<(&'static str, V)>> {
    let mut out = Vec::new();
    let sources = &page.inputs.media.day_sources;
    if let Some(stated) = page.field("capture_date") {
        out.push(("capture_date", temporal::parse(Some(stated))?.map_or(stated.clone(), |moment| V::Date(moment.day))));
        let source = page.field("capture_date_source").filter(|source| **source != V::Null).cloned();
        out.push(("capture_date_source", source.unwrap_or_else(|| V::str(&sources.file_metadata))));
    } else if page.inputs.media.captured.contains(file_kind) && !page.field("parent_media").is_some_and(V::truthy) {
        let saved = page.field("capture_saved_date").and_then(V::as_str).and_then(Date::parse);
        let found = match saved {
            Some(day) => Some((day, &sources.saved_name)),
            None => temporal::parse(page.field("captured"))?.map(|moment| (moment.day, &sources.captured_field)),
        };
        if let Some((day, source)) = found {
            out.extend([("capture_date", V::Date(day)), ("capture_date_source", V::str(source))]);
        }
    }
    let places = [("capture_lat", 90.0), ("capture_lon", 180.0)];
    for (field, limit) in places {
        let stated = match page.field(field) {
            Some(V::Int(value)) => Some(*value as f64),
            Some(V::Float(value)) => Some(*value),
            _ => None,
        };
        if let Some(value) = stated.filter(|value| value.abs() <= limit) {
            out.push((field, V::Float(value)));
        }
    }
    if places.iter().any(|(field, _)| page.field(field).is_some()) {
        out.push(("position_original", bound_path(&page.reading.fields).map_or(V::Null, V::str)));
    }
    Ok(out)
}

/// `picture_terms.terms`: the albums, folders, day and camera that a picture is found by.
pub fn picture_terms(page: &Page) -> Derived<Option<String>> {
    let rules = &page.inputs.media;
    if page.field("media_type").and_then(V::as_str).is_none_or(|kind| lower(kind) != rules.picture) {
        return Ok(None);
    }
    let mappings = mappings(&page.reading.fields);
    let mut words: Vec<String> = mappings.iter().filter_map(|[_, album, _]| album.clone()).collect();
    let paths: Vec<&String> = mappings.iter().filter_map(|[_, _, path]| path.as_ref()).collect();
    if !paths.is_empty() {
        words.extend(paths.into_iter().flat_map(|path| folders(path)).map(str::to_owned));
    } else if mappings.is_empty() {
        let folders = folders(page.path);
        let tree = folders.iter().position(|folder| rules.artifact_trees.contains(&casefold(folder)));
        words.extend(tree.iter().flat_map(|tree| &folders[tree + 1..]).map(|folder| (*folder).to_owned()));
    }
    if let Some(day) = capture_day(page)? {
        let month = MONTHS[day.month as usize - 1];
        words.extend([day.iso(), format!("{} {month} {}", day.day, day.year), format!("{month} {}", day.year)]);
    }
    for value in ["camera_make", "camera_model"].into_iter().filter_map(|field| page.field(field)) {
        if *value != V::Null {
            words.push(strip(&value.text()?).to_owned());
        }
    }
    let mut seen = BTreeSet::new();
    words.retain(|word| !word.is_empty() && seen.insert(casefold(word)));
    Ok(Some(words.join(" · ")).filter(|terms| !terms.is_empty()))
}

/// `adoption_plan.page_mappings`: each path of its original that the page names, as `MAPPING_FIELDS` says it.
fn mappings(fields: &V) -> Vec<[Option<String>; 3]> {
    let read = |entry: &V, spelled: fn(&str) -> String| {
        MAPPING_FIELDS.map(|field| {
            entry.get(field).and_then(V::as_str).filter(|text| !strip(text).is_empty()).map(spelled)
        })
    };
    let earlier = match fields.get("also_imported_from") {
        Some(V::Seq(entries)) => entries.as_slice(),
        _ => &[],
    };
    let mut out = vec![read(fields, nfc)];
    out.extend(earlier.iter().map(|entry| read(entry, str::to_owned)));
    out.retain(|[source, ..]| source.is_some());
    out
}

/// `PurePosixPath(path).parts[:-1]`.
fn folders(path: &str) -> Vec<&str> {
    let root = match path.len() - path.trim_start_matches('/').len() {
        0 => None,
        2 => Some("//"),
        _ => Some("/"),
    };
    let mut parts: Vec<&str> =
        root.into_iter().chain(path.split('/').filter(|part| !matches!(*part, "" | "."))).collect();
    parts.pop();
    parts
}

/// The day that the file states, by its own clock.
fn capture_day(page: &Page) -> Derived<Option<Date>> {
    if let Some(stated) = temporal::parse(page.field("capture_date"))? {
        return Ok(Some(stated.day));
    }
    Ok(match page.field("capture_time") {
        Some(V::DateTime(moment)) => Some(moment.date),
        Some(V::Str(text)) => temporal::read_iso(text.trim_matches(is_space))?.map(|read| match read {
            Iso::Day(day) => day,
            Iso::Instant(moment) => moment.date,
        }),
        _ => None,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn fields(entries: &[(&str, &str)]) -> V {
        V::Map(entries.iter().map(|(key, value)| (V::str(*key), V::str(*value))).collect())
    }

    /// A search that finds words the model was unsure of, or that loses the notes behind the extraction.
    #[test]
    fn unsure_words_leave_the_search_and_the_notes_stay() {
        let body = "## Extracted text\n\nsure\n\n<!-- exomem:sidecar-low-confidence-ocr -->\n## Low-confidence OCR\n\nunsure\n\
                    \n<!-- exomem:sidecar-preserved-notes -->\n## Preserved notes\n\nmine\n";
        let read = searched(body, &fields(&[("media_type", "image")])).unwrap();
        assert_eq!(
            read,
            "## Extracted text\n\nsure\n\n<!-- exomem:sidecar-preserved-notes -->\n## Preserved notes\n\nmine\n"
        );
        assert_eq!(searched(body, &fields(&[("type", "insight")])).unwrap(), body);
        // A site's own title that holds the words of the heading begins no text.
        let named = "# A talk on ## Extracted text\n\n## Extracted text\n\nsaid\n";
        assert_eq!(extracted_bounds(named).map(|(from, to)| &named[from..to]), Some("said"));
        assert_eq!(extracted_bounds("# A talk on ## Extracted text\n\nsaid\n"), None);
    }

    /// A search that finds a file by the words of the notice that its reading was stopped, or a note that quotes the
    /// notice and is no longer found by it.
    #[test]
    fn the_notice_of_a_stopped_reading_is_no_text_of_the_file() {
        let body = format!(
            "## Extracted text\n\n{NOTICE_OPENING}it was long. More follows.]\n\nquay\n{PAGE_NOTICE}\n {PAGE_NOTICE}\npier\n"
        );
        let kept = format!("## Extracted text\n\n\nquay\n {PAGE_NOTICE}\npier\n");
        for field in ["media_type", "part_of", "extracted_by"] {
            assert_eq!(searched(&body, &fields(&[(field, "")])).unwrap(), kept, "{field}");
        }
        assert_eq!(searched(&body, &fields(&[("type", "insight")])).unwrap(), body);
    }

    /// A page that names a video and takes its scopes without standing in its frames folder, or a frame that loses them
    /// and is read by a caller whom the video is kept from.
    #[test]
    fn only_a_page_in_the_frames_folder_takes_the_scopes_of_the_video() {
        let page = |path: &str, video: &str| video_page(path, &fields(&[("parent_media", video)]));
        assert_eq!(page("a/b.mp4.frames/1.jpg.md", "a/b.mp4"), Ok(Some("a/b.mp4.md".to_owned())));
        assert_eq!(page("a/b.mp4.frames/deep/1.jpg.md", "a/b.mp4"), Ok(None));
        assert_eq!(page("a/1.jpg.md", "a/b.mp4"), Ok(None));
        assert_eq!(page("a/b.mp4.frames/1.jpg.md", "/a/b.mp4"), Ok(None));
        assert_eq!(page(".frames/1.jpg.md", "/"), Ok(None));
        let respelled = Refusal("a frame that spells the path of its video in another way");
        assert_eq!(page("a/b.mp4.frames/1.jpg.md", "a//b.mp4"), Err(respelled));
    }

    /// A name in a transcript that links the page to a person whom no author named.
    #[test]
    fn a_transcript_is_no_prose_and_an_unproven_notes_title_hides_the_page() {
        let read_by_model = BTreeSet::from(["audio".to_owned()]);
        let span = |text: &str, kind: &str| machine_text(text, &fields(&[("media_type", kind)]), &read_by_model);
        let marked = "é\n## Extracted text\nsaid\n<!-- exomem:sidecar-artifact -->\nrest";
        assert_eq!(span(marked, "audio"), Some((19, 24)));
        assert_eq!(span(marked, "pdf"), None);
        let unproven = "## Extracted text\nsaid\n## Preserved notes\nmine";
        assert_eq!(span(unproven, "audio"), Some((0, unproven.len())));
        let digest = "a".repeat(64);
        let artifact = format!("## Artifact\n\n- Original filename: `a.mp3`\n- SHA-256: `{digest}`\n- Bytes: 12\n");
        let head = "## Extracted text\nsaid";
        assert_eq!(span(&format!("{head}\n{artifact}"), "audio"), Some((17, head.len())));
        let followed = format!("{head}\n{artifact}more");
        assert_eq!(span(&followed, "audio"), Some((17, followed.len())));
    }

    #[test]
    fn folders_are_those_of_a_posix_path() {
        assert_eq!(folders("/a/./b//c.png"), ["/", "a", "b"]);
        assert_eq!(folders("//a/c.png"), ["//", "a"]);
        assert!(folders("c.png").is_empty());
    }
}
