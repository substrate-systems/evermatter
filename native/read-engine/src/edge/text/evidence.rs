//! The page of a file that the same save places.

use serde::Deserialize;

use super::fields::{claim, Fields};
use super::note::items;
use super::recap::{block, scalar};
use super::Body;
use crate::derive::value::V;
use crate::derive::{parse, pyjson};
use crate::json::J;
use crate::model::PageRef;
use crate::protocol::Reason;
use crate::save::Refusal;

/// `fields::fields` of the page of the new file `original`. That one refuses each page that names an original, since
/// Python writes the custody of the original anew with it. A file that comes with this very commit has none yet, and
/// gets it from its page (`save::canonical`).
pub fn fields(page: &PageRef, body: &Body, original: &PageRef) -> Result<Fields, Refusal> {
    let unread = |_| Refusal::Engine(Reason::PageUnported);
    let text = std::str::from_utf8(body.bytes()).map_err(|_| Refusal::Engine(Reason::PageUnported))?;
    let fields = parse::lenient_fields(text).map_err(unread)?;
    let within = fields.get("governance_companion").and_then(|companion| companion.get("artifact_path"));
    let named = [fields.get("evidence_file"), fields.get("data_file"), within];
    let is_another = named.into_iter().flatten().any(|path| path.as_str() != Some(original.as_str()));
    if is_another || fields.has("raw_protection") || fields.has("transcription") {
        return Err(Reason::PageUnported.into());
    }
    let json: Option<J> = fields.truthy().then(|| V::json(&fields)).transpose().map_err(unread)?;
    Ok(Fields { json: json.map(|json| pyjson::dumps(&json, pyjson::UNICODE_SORTED)), claim: claim(page, body.bytes())? })
}

/// The bytes of the file that keeps `text`: the text's own, with nothing stripped or added.
pub fn original(text: &str) -> Body {
    Body(text.as_bytes().to_vec())
}

/// The headings over what a file of rows, and one that is shown as text, are found to hold.
const DATASET: &str = "## Dataset";
const PREVIEW: &str = "## Text preview";
/// The heading over the caption, and the mark of the section that describes a file without one.
const DESCRIPTION: &str = "## Description";
const DESCRIBED: &str = "<!-- exomem:sidecar-artifact -->";

/// What Python found in the bytes of an uploaded file, for its page (`source_inspection.Inspection`).
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Inspected {
    pub status: String,
    /// The format of a file of rows, and how many it has. A file without one is shown as text.
    pub format: Option<String>,
    pub rows: Option<u64>,
    pub body: String,
}

/// The page of a new file (`preserve._render_sidecar`), for a file that nobody transcribed.
pub struct Sidecar<'a> {
    /// The header field that holds the page's id, and the id.
    pub id: (&'a str, &'a str),
    /// The title that the capture sets, and the field and the value that say so.
    pub title: Option<&'a str>,
    pub title_mark: (&'a str, &'a str),
    /// What a file is called in the title of a page that has no other.
    pub label: &'a str,
    pub kind: &'a str,
    /// The time to the second, such as `2026-03-10T09:00:21Z`.
    pub captured: &'a str,
    pub topics: &'a [String],
    /// The name of the tree, and the two folders in it.
    pub folders: [&'a str; 3],
    pub tags: &'a [String],
    pub description: Option<&'a str>,
    /// The file: its name, its path in the vault, its hash and size, and its media kind.
    pub name: &'a str,
    pub path: &'a str,
    pub sha256: &'a str,
    pub size: u64,
    pub media: Option<&'a str>,
    pub preview_requested_sha256: Option<&'a str>,
    /// What an uploaded file is found to hold. Nobody looks into a text.
    pub inspected: Option<&'a Inspected>,
    /// Whether a later worker reads the file's text (`media_processing.render_pending_page`). A text is read already.
    pub is_pending: bool,
}

impl Sidecar<'_> {
    pub fn page(&self) -> Option<Body> {
        let (Sidecar { name, sha256, size, .. }, path) = (self, scalar(self.path)?);
        let title = self.title.map_or_else(|| format!("{}: {name}", self.label), str::to_owned);
        let mut lines = vec![
            "---".to_owned(),
            "type: source".to_owned(),
            format!("{}: {}", self.id.0, self.id.1),
            format!("title: {}", scalar(&title)?),
        ];
        lines.extend(self.title.map(|_| format!("{}: {}", self.title_mark.0, self.title_mark.1)));
        lines.extend([format!("source_type: {}", self.kind), format!("captured: {}", self.captured)]);
        if !self.topics.is_empty() {
            lines.push(format!("topics: [{}]", items(self.topics)?));
        }
        let format = self.inspected.and_then(|inspected| inspected.format.as_ref());
        if let Some(inspected) = self.inspected {
            lines.push(format!("inspection_status: {}", inspected.status));
            if let Some(format) = format {
                lines.extend([format!("data_file: {path}"), format!("format: {format}")]);
                lines.extend(inspected.rows.map(|rows| format!("rows: {rows}")));
            }
        }
        let class = if self.media.is_some() { "media" } else { "binary" };
        // The worker's page has the path in quotes at every mark, and the page of a text only where YAML needs them.
        let pointer = if self.is_pending { path.clone() } else { block(self.path)? };
        lines.extend(self.media.iter().flat_map(|media| {
            [format!("media_type: {media}"), format!("evidence_file: {pointer}")]
        }));
        lines.extend(self.is_pending.then(|| "extracted_by: pending".to_owned()));
        let shown = scalar(name)?;
        // The page of a file of rows names its file by `data_file` alone.
        if format.is_none() {
            lines.extend([
                "governance_companion:".to_owned(),
                "  version: 1".to_owned(),
                "  state: classified".to_owned(),
                format!("  artifact_class: {class}"),
                format!("  artifact_path: {path}"),
                format!("  artifact_sha256: {sha256}"),
                format!("  artifact_size: {size}"),
            ]);
            lines.extend(self.media.iter().flat_map(|media| {
                [format!("  media_type: {media}"), format!("  original_filename: {shown}")]
            }));
            lines.push("  semantics:".to_owned());
            lines.extend(["projects", "tags", "types", "classes"].map(|field| format!("    {field}: []")));
        }
        let facts = [
            format!("original_filename: {shown}"),
            format!("binary_sha256: {sha256}"),
            format!("binary_size: {size}"),
        ];
        let ends = [format!("tags: [{}]", items(self.tags)?), "ingested_into: []".to_owned()];
        if self.is_pending {
            // Python sets these fields in the finished page, so they stand at the header's end.
            lines.extend(ends.into_iter().chain(["processing_state: pending".to_owned()]).chain(facts));
            lines.extend(["binary_mtime_ns: null", "binary_ctime_ns: null"].map(str::to_owned));
        } else {
            lines.extend(facts.into_iter().chain(ends));
        }
        lines.extend(self.preview_requested_sha256.map(|digest| format!("preview_requested_sha256: \"{digest}\"")));
        lines.extend([
            "---".to_owned(),
            String::new(),
            format!("# {title}"),
            String::new(),
            format!("Preserved under `{}/`.", self.folders.join("/")),
            String::new(),
        ]);
        if let Some(description) = self.description {
            lines.extend([DESCRIPTION, "", description, ""].map(str::to_owned));
        }
        if let Some(inspected) = self.inspected {
            let heading = if format.is_some() { DATASET } else { PREVIEW };
            lines.extend([heading, "", &inspected.body, ""].map(str::to_owned));
        }
        if self.media.is_some() {
            lines.extend(["## Extracted text", ""].map(str::to_owned));
        }
        if self.description.is_none() && !self.is_pending {
            lines.extend([
                DESCRIBED.to_owned(),
                "## Artifact".to_owned(),
                String::new(),
                format!("- Original filename: `{name}`"),
                format!("- SHA-256: `{sha256}`"),
                format!("- Bytes: {size}"),
                String::new(),
            ]);
        }
        Some(Body(lines.join("\n").into_bytes()))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const FILE: Sidecar = Sidecar {
        id: ("own_id", "1"),
        title: None,
        title_mark: ("set_by", "hand"),
        label: "Kept",
        kind: "other",
        captured: "2026-03-10T09:00:21Z",
        topics: &[],
        folders: ["Kept", "Pier", "Tides"],
        tags: &[],
        description: None,
        name: "a #1.csv",
        preview_requested_sha256: None,
        path: "Kept/Pier/Tides/a #1.csv",
        sha256: "00ff",
        size: 7,
        media: None,
        inspected: None,
        is_pending: false,
    };

    fn shown(file: Sidecar) -> String {
        String::from_utf8(file.page().unwrap().bytes().to_vec()).unwrap()
    }

    /// Custody reads the format of the file from these lines, and a second pointer would be one more to keep in step.
    #[test]
    fn a_file_of_rows_is_named_by_its_card_alone() {
        let inspected = Inspected { status: "ready".into(), format: Some("csv".into()), rows: Some(0), body: "Nothing.".into() };
        let made = shown(Sidecar { inspected: Some(&inspected), ..FILE });
        let fields = "captured: 2026-03-10T09:00:21Z\ninspection_status: ready\ndata_file: \"Kept/Pier/Tides/a #1.csv\"\n\
                      format: csv\nrows: 0\noriginal_filename: \"a #1.csv\"\nbinary_sha256: 00ff\nbinary_size: 7\ntags: []\n\
                      ingested_into: []\n---\n";
        assert!(made.contains(fields), "{made}");
        assert!(made.contains("`Kept/Pier/Tides/`.\n\n## Dataset\n\nNothing.\n\n<!-- exomem:sidecar-artifact -->\n## Artifact\n"), "{made}");
    }

    #[test]
    fn a_file_that_is_shown_as_text_keeps_its_companion() {
        let inspected = Inspected { status: "ready".into(), format: None, rows: None, body: "```text\na\n```".into() };
        let made = shown(Sidecar { inspected: Some(&inspected), description: Some("Old"), ..FILE });
        assert!(made.contains("\ninspection_status: ready\ngovernance_companion:\n"), "{made}");
        assert!(made.ends_with("## Description\n\nOld\n\n## Text preview\n\n```text\na\n```\n"), "{made}");
    }

    /// A page that differs from the one that the worker would write is committed a second time.
    #[test]
    fn a_file_whose_text_is_still_to_be_read_says_so_at_the_end_of_its_header() {
        let made = shown(Sidecar { media: Some("text"), is_pending: true, ..FILE });
        assert!(made.contains("evidence_file: \"Kept/Pier/Tides/a #1.csv\"\nextracted_by: pending\ngovernance_companion:\n"), "{made}");
        let end = "tags: []\ningested_into: []\nprocessing_state: pending\noriginal_filename: \"a #1.csv\"\nbinary_sha256: 00ff\n\
                   binary_size: 7\nbinary_mtime_ns: null\nbinary_ctime_ns: null\n---\n\n# Kept: a #1.csv\n\n\
                   Preserved under `Kept/Pier/Tides/`.\n\n## Extracted text\n";
        assert!(made.ends_with(end), "{made}");
    }

    #[test]
    fn preview_demand_is_the_last_field_of_filed_evidence() {
        let made = shown(Sidecar { media: Some("image"), is_pending: true, preview_requested_sha256: Some("00ff"), ..FILE });
        assert!(made.contains("binary_ctime_ns: null\npreview_requested_sha256: \"00ff\"\n---\n"), "{made}");
    }
}
