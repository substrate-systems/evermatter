//! What the store keeps of a page's header beside its bytes.

use super::Body;
use crate::derive::{page, parse, pyjson, Derived};
use crate::json::J;
use crate::model::PageRef;
use crate::protocol::Reason;
use crate::save::Refusal;

/// Keys that bind a page to the bytes of an original (`originals.SCALAR_POINTERS` and `NESTED_POINTERS`) or say that it
/// was transcribed from one. Python then writes the custody of that original too.
pub(crate) const CUSTODY: [&str; 5] =
    ["evidence_file", "data_file", "raw_protection", "governance_companion", "transcription"];

#[derive(Debug, PartialEq)]
pub struct Fields {
    /// `write.frontmatter_json`.
    pub json: Option<String>,
    /// `memory_refs.claimed_id`: the id that the page claims, or nothing.
    pub claim: String,
}

/// The stored fields of `body` at `page`. A page of an original, or a header that this engine cannot read as Python
/// does, is refused.
pub fn fields(page: &PageRef, body: &Body) -> Result<Fields, Refusal> {
    let Ok(text) = std::str::from_utf8(body.bytes()) else {
        return Ok(Fields { json: None, claim: String::new() });
    };
    read(text, page.is_markdown()).map_err(|_| Reason::PageUnported)?.ok_or(Reason::PageUnported.into())
}

/// None for a page of an original.
fn read(text: &str, may_claim: bool) -> Derived<Option<Fields>> {
    let fields = parse::lenient_fields(text)?;
    if CUSTODY.iter().any(|key| fields.has(key)) {
        return Ok(None);
    }
    let json = fields.truthy().then(|| fields.json()).transpose()?;
    Ok(Some(Fields {
        json: json.map(|fields: J| pyjson::dumps(&fields, pyjson::UNICODE_SORTED)),
        claim: claimed(text, may_claim)?,
    }))
}

/// `Fields::claim` of a page that the save leaves as it is.
pub fn claim(page: &PageRef, body: &[u8]) -> Result<String, Refusal> {
    let text = std::str::from_utf8(body).unwrap_or_default();
    claimed(text, page.is_markdown()).map_err(|_| Reason::PageUnported.into())
}

fn claimed(text: &str, may_claim: bool) -> Derived<String> {
    if !may_claim {
        return Ok(String::new());
    }
    // An id is read from the text with line feeds alone.
    let fields = match text.contains('\r') {
        true => parse::lenient_fields(&text.replace("\r\n", "\n").replace('\r', "\n"))?,
        false => parse::lenient_fields(text)?,
    };
    Ok(page::identity(&fields)?.id.unwrap_or_default())
}

/// Whether two stored headers differ in more than the time of the last save.
pub fn changed(before: Option<&str>, after: Option<&str>) -> bool {
    let read = |json: Option<&str>| {
        let mut fields: serde_json::Map<String, serde_json::Value> =
            json.and_then(|json| serde_json::from_str(json).ok()).unwrap_or_default();
        fields.remove("updated");
        fields
    };
    read(before) != read(after)
}
