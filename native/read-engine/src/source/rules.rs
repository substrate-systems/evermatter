//! What a save of a recap takes from the vault's registries and layout, by name. Python states all of it
//! (`evermatter.save_state_sources`), so no folder and no kind of source stands in the engine.

use std::collections::{BTreeMap, BTreeSet};

use serde::Deserialize;

use super::listing::{Listed, Scratch};
use crate::save::secrets::Secrets;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    /// Whether the registries have no fault, need no approval that a save would have to bind and give the kind no class
    /// of its own.
    pub is_sound: bool,
    /// Whether the editor opens the managed folder as its root, although the vault is above it.
    pub is_inside: bool,
    /// The Markdown files that an editor lists besides the pages. Empty where a link is a whole path.
    pub others: Vec<String>,
    /// The file that says the vault is installed.
    pub manifest: String,
    /// The kind of source that a recap is.
    pub kind: String,
    /// The folder of the owner's recaps, and its name.
    pub folder: String,
    pub folder_name: String,
    /// The folder of all sources, those of its folders that the disk has, which others are none, and what the index says of
    /// each folder, or of one that nothing describes.
    pub sources: String,
    pub on_disk: BTreeSet<String>,
    pub scratch: Scratch,
    pub folder_texts: BTreeMap<String, String>,
    pub other_text: String,
    pub listed: Listed,
    /// The index of all sources, the index of the vault, and the log.
    pub sources_index: String,
    pub index: String,
    pub log: String,
    /// The folder of the history entries, and how one names a recap's revision.
    pub history: String,
    pub operation: String,
    /// The prefix of every Entity page.
    pub entities: String,
    /// The header fields that hold a page's id and its classes.
    pub id_field: String,
    pub class_field: String,
    /// None while a recap with a class is Python's.
    pub classes: Option<crate::classes::Rules>,
    pub secrets: Secrets,
    /// The ids of the sources that a correction replaced. No answer shows one of them.
    pub corrected: BTreeSet<String>,
    /// Checked as `original::Stated` at the door and read only by a save of an original.
    #[serde(rename = "originals")]
    _originals: Option<serde::de::IgnoredAny>,
}
