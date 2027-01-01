//! Domain packs (`domain_packs`). The core makes one save of them, the export, and Python serves every other command.

mod archive;
mod checks;
pub(crate) mod export;
mod format;
mod symbols;
mod yaml_text;

use crate::protocol::Reason;

/// What the engine does not read as Python surely does: a text that two readers may read differently, or a pack that
/// Python refuses.
const UNPORTED: Reason = Reason::PageUnported;

/// `symbols.SLUG.fullmatch`.
fn is_slug(text: &str) -> bool {
    text.split('-').all(|word| !word.is_empty() && word.bytes().all(|byte| matches!(byte, b'0'..=b'9' | b'a'..=b'z')))
}
