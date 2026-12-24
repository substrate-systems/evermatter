//! The page of a file that the same save places.

use super::fields::{claim, Fields};
use super::recap::scalar;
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

/// The heading over the caption, and the mark of the section that describes a file without one.
const DESCRIPTION: &str = "## Description";
const DESCRIBED: &str = "<!-- exomem:sidecar-artifact -->";

/// The page of a new file (`preserve._render_sidecar`), for a file that Python neither inspects nor transcribes.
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
}

impl Sidecar<'_> {
    pub fn page(&self) -> Option<Body> {
        let list = |items: &[String]| Some(items.iter().map(|item| scalar(item)).collect::<Option<Vec<_>>>()?.join(", "));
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
            lines.push(format!("topics: [{}]", list(self.topics)?));
        }
        let class = if self.media.is_some() { "media" } else { "binary" };
        lines.extend(self.media.iter().flat_map(|media| {
            [format!("media_type: {media}"), format!("evidence_file: {}", self.path)]
        }));
        lines.extend([
            "governance_companion:".to_owned(),
            "  version: 1".to_owned(),
            "  state: classified".to_owned(),
            format!("  artifact_class: {class}"),
            format!("  artifact_path: {path}"),
            format!("  artifact_sha256: {sha256}"),
            format!("  artifact_size: {size}"),
        ]);
        let shown = scalar(name)?;
        lines.extend(self.media.iter().flat_map(|media| {
            [format!("  media_type: {media}"), format!("  original_filename: {shown}")]
        }));
        lines.push("  semantics:".to_owned());
        lines.extend(["projects", "tags", "types", "classes"].map(|field| format!("    {field}: []")));
        lines.extend([
            format!("original_filename: {shown}"),
            format!("binary_sha256: {sha256}"),
            format!("binary_size: {size}"),
            format!("tags: [{}]", list(self.tags)?),
            "ingested_into: []".to_owned(),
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
        if self.media.is_some() {
            lines.extend(["## Extracted text", ""].map(str::to_owned));
        }
        if self.description.is_none() {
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
