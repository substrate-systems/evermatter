//! Changes to the settings of the person, which stand in files beside the store (`memory_settings`, `configure_memory`).
//!
//! Python judges the call and speaks the reply. It sends one change at a time, and the change is made here under the lock
//! that Python's own writer of the same file takes, so that neither loses what the other wrote. A refusal left the file
//! as it was, and Python makes the change. What Python would not have written byte for byte is refused.

pub mod file;

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

use crate::derive::pyjson::{dumps, COMPACT, DEFAULT};
use crate::json::J;
use crate::review::{self, dispose, parsed, state, write};
use file::{digest, replace, Place, Written};

/// The files of one person, which nobody else may read.
const PRIVATE: u32 = 0o600;
/// The machine's config file, as the process mask cuts it.
const SHARED: u32 = 0o666;

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    id: String,
    #[allow(dead_code)]
    op: String,
    /// On `boot_ns`. A frame that waited in a socket changes nothing after it.
    until_ns: u64,
    change: Change,
}

#[derive(Debug, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
enum Change {
    /// How much the assistant does unasked (`prominence_preferences`), for everything or for one context.
    Involvement {
        place: Place,
        /// The revision that the caller saw: the digest of the file, or `missing`.
        expected: String,
        context: Option<String>,
        /// None takes the value of the context away.
        value: Option<String>,
        change_id: String,
    },
    /// A file of one value (`time_zone_setting`, `reporting_detail`).
    Single {
        place: Place,
        name: String,
        /// None takes the file away.
        value: Option<String>,
        is_compact: bool,
    },
    /// What the assistant may do unasked for one class of actions (`envelope`), in the machine's config file.
    Permission {
        place: Place,
        /// The digest of the file that Python read, and of which it knows what the change makes.
        expected: String,
        class: String,
        value: Option<String>,
    },
    /// The standing choice for one family of notices (`review_state`).
    Notice {
        place: Box<state::Place>,
        rules: Box<review::Rules>,
        /// As in `Permission`.
        expected: String,
        asked: dispose::Disposition,
    },
}

/// Why nothing changed, so that Python may make the change.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Refusal {
    /// Another writer kept the lock for the whole time, or the frame came late.
    Busy,
    LockUnavailable,
    /// The folder of the file is not there. Python makes it with the rights that it needs.
    FolderMissing,
    /// The file is a link, no plain file, too long, or cannot be read.
    Unsafe,
    /// The file changed since the caller looked.
    Moved,
    /// The change would leave the file as it is.
    Unchanged,
    /// Python would write the rest of the file otherwise than it stands, so it was written by hand or by an old release.
    Spelling,
    Publication,
    #[serde(untagged)]
    Review(state::Refusal),
}

/// Answer one frame `setting`. None for a frame that is none.
pub fn answer(frame: serde_json::Map<String, Value>) -> Option<Value> {
    let request = serde_json::from_value::<Request>(Value::Object(frame)).ok()?;
    let mut answer = match make(request.change, request.until_ns) {
        Ok(Made::File(Written { digest, marks })) => json!({"status": "saved", "digest": digest, "marks": marks}),
        Ok(Made::Notice { reply, digest, marks }) => json!({"status": "saved", "digest": digest, "marks": marks, "reply": reply}),
        Ok(Made::Unsettled) => json!({"status": "unsettled"}),
        Err(refusal) => json!({"status": "refused", "reason": refusal}),
    };
    answer["id"] = Value::from(request.id);
    answer["op"] = Value::from(OP);
    Some(answer)
}

/// The name of the frame.
pub const OP: &str = "setting";

enum Made {
    File(Written),
    /// What Python's writer returns. `vocabulary_review_index` still describes the state before this change.
    Notice { reply: J, digest: String, marks: state::VocabularyBehind },
    /// The change may hold and may be lost.
    Unsettled,
}

fn make(change: Change, until: u64) -> Result<Made, Refusal> {
    match change {
        Change::Involvement { place, expected, context, value, change_id } => replace(&place, PRIVATE, until, |stored| {
            involvement(stored, &expected, context.as_deref(), value.as_deref(), &change_id)
        }),
        Change::Single { place, name, value, is_compact } => replace(&place, PRIVATE, until, |stored| {
            let record = value.map(|value| J::obj([("schema", J::Int(1)), (name.as_str(), J::Str(value))]));
            match (record, stored) {
                (None, None) => Err(Refusal::Unchanged),
                (record, _) => Ok(record.map(|record| dumps(&record, if is_compact { COMPACT } else { DEFAULT }))),
            }
        }),
        Change::Permission { place, expected, class, value } => replace(&place, SHARED, until, |stored| {
            if digest(stored) != expected {
                return Err(Refusal::Moved);
            }
            permission(stored, &class, value.as_deref()).map(Some)
        }),
        Change::Notice { place, rules, expected, asked } => {
            let (outcome, digest) = dispose::save(&place, &expected, &asked, &rules, until).map_err(Refusal::Review)?;
            return Ok(match outcome {
                state::Outcome::Saved { reply, vocabulary: marks } => Made::Notice { reply, digest, marks },
                state::Outcome::Unsettled => Made::Unsettled,
            });
        }
    }
    .map(Made::File)
}

/// `prominence_preferences.set_preference` and `clear_preference`. None takes the record away, because one without a
/// choice is the absent one.
fn involvement(
    stored: Option<&[u8]>, expected: &str, context: Option<&str>, value: Option<&str>, change_id: &str,
) -> Result<Option<String>, Refusal> {
    if digest(stored) != expected {
        return Err(Refusal::Moved);
    }
    let record = |level: &J, contexts: &[(String, J)], change_id: &str| {
        dumps(
            &J::obj([
                ("schema", J::Int(2)),
                ("prominence", level.clone()),
                ("contexts", J::Obj(contexts.to_vec())),
                ("change_id", J::str(change_id)),
            ]),
            COMPACT,
        )
    };
    let (mut level, mut contexts) = (J::Null, Vec::new());
    if let Some(stored) = stored {
        let held = parsed(stored).ok_or(Refusal::Spelling)?;
        let (Some(held_level), Some(J::Obj(held_contexts)), Some(J::Str(held_id))) =
            (held.get("prominence"), held.get("contexts"), held.get("change_id"))
        else {
            return Err(Refusal::Spelling);
        };
        // Python orders the contexts by name. Its first record had none, and Python brings that one up.
        if record(held_level, held_contexts, held_id).as_bytes() != stored || !held_contexts.is_sorted_by(|a, b| a.0 < b.0) {
            return Err(Refusal::Spelling);
        }
        (level, contexts) = (held_level.clone(), held_contexts.clone());
    }
    let new = value.map(J::str);
    match context {
        None => {
            let new = new.ok_or(Refusal::Unchanged)?;
            if level == new {
                return Err(Refusal::Unchanged);
            }
            level = new;
        }
        Some(context) => match (contexts.binary_search_by(|(name, _)| name.as_str().cmp(context)), new) {
            (Ok(place), Some(new)) if contexts[place].1 != new => contexts[place].1 = new,
            (Err(place), Some(new)) => contexts.insert(place, (context.to_owned(), new)),
            (Ok(place), None) => drop(contexts.remove(place)),
            _ => return Err(Refusal::Unchanged),
        },
    }
    Ok((level != J::Null || !contexts.is_empty()).then(|| record(&level, &contexts, change_id)))
}

/// `envelope.set_disposition` and `reset_disposition`, inside `mode.changed_config`.
fn permission(stored: Option<&[u8]>, class: &str, value: Option<&str>) -> Result<String, Refusal> {
    const KEY: &str = "envelope";
    // Python judges a file that is not there, with the places that a config can have.
    let stored = stored.ok_or(Refusal::Spelling)?;
    let Some(J::Obj(mut config)) = parsed(stored) else { return Err(Refusal::Spelling) };
    if !is_plain(&config) || spelled(&config).as_bytes() != stored {
        return Err(Refusal::Spelling);
    }
    let mut overrides = match config.iter().find(|(name, _)| name == KEY) {
        None => Vec::new(),
        Some((_, J::Obj(overrides))) => overrides.clone(),
        Some(_) => return Err(Refusal::Spelling),
    };
    match value {
        Some(value) => put(&mut overrides, class, J::str(value)),
        None => overrides.retain(|(name, _)| name != class),
    }
    put(&mut config, "schema", J::Int(1));
    if overrides.is_empty() {
        config.retain(|(name, _)| name != KEY);
    } else {
        put(&mut config, KEY, J::Obj(overrides));
    }
    Ok(spelled(&config))
}

/// `json.dumps(config, indent=2)`.
fn spelled(config: &[(String, J)]) -> String {
    let mut text = String::new();
    write(&J::Obj(config.to_vec()), 0, DEFAULT, &mut text);
    text
}

/// Whether Python reads the same out of it: no name comes twice, and no number is past what both hold.
fn is_plain(entries: &[(String, J)]) -> bool {
    fn plain(value: &J) -> bool {
        match value {
            J::Big(_) => false,
            J::Float(value) => value.is_finite(),
            J::Arr(items) => items.iter().all(plain),
            J::Obj(entries) => is_plain(entries),
            _ => true,
        }
    }
    let mut seen = std::collections::HashSet::new();
    entries.iter().all(|(name, value)| seen.insert(name) && plain(value))
}

/// `dict[name] = value`: a name that is there keeps its place.
fn put(entries: &mut Vec<(String, J)>, name: &str, value: J) {
    match entries.iter_mut().find(|(held, _)| held == name) {
        Some((_, held)) => *held = value,
        None => entries.push((name.to_owned(), value)),
    }
}

#[cfg(test)]
mod tests {
    use std::fs::{self, File};
    use std::io::Write;
    use std::os::fd::FromRawFd;

    use super::*;
    use crate::review::state::tests::{Watched, WATCHED};

    /// The frames of `native/test_settings_writers.py`, and the descriptor that takes one line for each answer.
    const FRAMES: &str = "EVERMATTER_SETTING_FRAMES";
    const ANSWERS: &str = "EVERMATTER_SETTING_ANSWERS";

    #[derive(Deserialize)]
    struct Frames {
        frames: Vec<serde_json::Map<String, Value>>,
        /// `die` or `stop`, and the point.
        at: Option<(String, String)>,
    }

    #[test]
    #[ignore = "native/test_settings_writers.py gives the frames and runs it"]
    fn answer_the_frames() {
        let given = fs::read(std::env::var_os(FRAMES).expect("the file of the frames")).expect("the frames");
        let given: Frames = serde_json::from_slice(&given).expect("the frames are JSON");
        let descriptor = std::env::var(ANSWERS).expect("a descriptor").parse().expect("a number");
        // SAFETY: the parent opened this descriptor for this process, and nothing else here uses it.
        let answers = unsafe { File::from_raw_fd(descriptor) };
        let watched = WATCHED.get_or_init(|| Watched { at: given.at, order: None, answers });
        for frame in given.frames {
            let answer = answer(frame).expect("a frame that the engine reads");
            (&watched.answers).write_all(format!("{answer}\n").as_bytes()).expect("an answer");
        }
    }
}
