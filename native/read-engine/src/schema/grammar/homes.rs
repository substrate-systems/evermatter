//! What `homes._check` and `homes._Adapter.admission` ask of a home: a folder of its own, and topics and projects that no
//! other active home serves.

use std::collections::BTreeMap;

use serde::Deserialize;

use super::fixed::{named, parts};
use crate::derive::unicode::{casefold, nfc};
use crate::note::{back, require};
use crate::protocol::Reason::{ArgsUnported, PageUnported};
use crate::save::Refusal;
use crate::schema::delta::Entry;

// The attributes that `homes.SPEC` fixes.
const FOLDER: &str = "folder";
const SERVED: [&str; 2] = ["topics", "projects"];
/// `homes.MAX_SEGMENT_BYTES`.
const MAX_PART: usize = 255;
/// The files that the router leaves out end so (`semantic_contract._path_excluded_from_compiled_destination`). A folder
/// that is called like a file is Python's.
const PAGE: &str = ".md";

/// The state of the grammar (`save_state_schema._homes`).
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Homes {
    /// The folder that every home is in, which a value may leave out.
    parent: String,
    /// The case-folded names below which the router files no page, and those of the shipped types' folders.
    exempt: Vec<String>,
    shipped: Vec<String>,
    /// None for a layout that keeps homes apart from every other folder.
    areas: Option<Areas>,
    pub claims: Vec<String>,
    pub counts: Option<BTreeMap<String, i64>>,
}

/// The first folders that something else holds, each as `held_fs.vault_name_key` gives it (`layout.area_holder`).
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Areas {
    layers: Vec<String>,
    types: Vec<Area>,
}

#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Area {
    /// The key of the note type.
    owner: String,
    name: String,
    /// Whether a home may lie below it.
    is_compiled: bool,
}

struct Home<'a> {
    entry: &'a Entry,
    folder: String,
    served: [Vec<&'a str>; 2],
}

impl Homes {
    pub fn check(&self, entries: &[Entry]) -> Result<(), Refusal> {
        let homes = entries.iter().map(|entry| self.home(entry)).collect::<Result<Vec<_>, _>>()?;
        for (at, one) in homes.iter().enumerate() {
            for other in &homes[..at] {
                require(one.folder != other.folder, PageUnported)?;
                let shares = |(mine, theirs): (&Vec<&str>, &Vec<&str>)| mine.iter().any(|key| theirs.contains(key));
                let are_active = one.entry.is_active() && other.entry.is_active();
                require(!(are_active && one.served.iter().zip(&other.served).any(shares)), PageUnported)?;
            }
        }
        Ok(())
    }

    fn home<'a>(&self, entry: &'a Entry) -> Result<Home<'a>, Refusal> {
        let below = self.below(entry)?;
        let folded: Vec<String> = [self.parent.as_str()].iter().chain(&below).map(|part| casefold(part)).collect();
        require(folded.iter().all(|part| !self.exempt.contains(part)), PageUnported)?;
        require(folded.last().is_some_and(|name| !name.ends_with(PAGE)), PageUnported)?;
        require(folded.len() != 2 || !self.shipped.contains(&folded[1]), PageUnported)?;
        let served = [named(entry, SERVED[0])?, named(entry, SERVED[1])?];
        require(served.iter().any(|keys| !keys.is_empty()), PageUnported)?;
        Ok(Home { entry, folder: folded.join("/"), served })
    }

    /// `homes._folder_parts` without the folder that every home is in.
    fn below<'a>(&self, entry: &'a Entry) -> Result<Vec<&'a str>, Refusal> {
        let folder = entry.attribute(FOLDER).and_then(|folder| folder.as_str()).ok_or_else(|| back(PageUnported))?;
        let mut parts = parts(folder)?;
        require(parts.iter().all(|part| part.len() <= MAX_PART), PageUnported)?;
        if parts[0] == self.parent {
            parts.remove(0);
            require(!parts.is_empty(), PageUnported)?;
        } else {
            require(parts.len() == 1, PageUnported)?;
        }
        Ok(parts)
    }

    /// `homes._Adapter.admission`.
    pub fn admits(&self, entry: &Entry) -> Result<(), Refusal> {
        let Some(areas) = self.areas.as_ref().filter(|_| entry.is_active()) else { return Ok(()) };
        let below = self.below(entry)?;
        let name = casefold(&nfc(below[0]));
        let holds = |area: &Area| area.owner != entry.key && area.name == name && !(below.len() > 1 && area.is_compiled);
        require(!areas.layers.contains(&name) && !areas.types.iter().any(holds), ArgsUnported)
    }
}
