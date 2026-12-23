//! The page of a file that the same save places.

use super::fields::{claim, Fields};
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
