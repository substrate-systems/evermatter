//! The vocabulary that a conversation was not told about (`vocabulary_delta.for_packet`).
//!
//! The worker reads the vault's registries and what the conversation was last told. The engine lists the entries that are
//! newer than that, as many as there is room for. Python's reply carries the block only once its delivery is recorded, so
//! the engine leaves that claim to the door, which drops the block when it loses the claim.

use serde::Deserialize;
use serde_json::Value;

use super::super::asked::Asked;
use super::super::parts::{rules, Draft, Part};
use super::super::Recall;
use crate::json::J;
use crate::protocol::Reason;

const KEY: &str = "vocabulary_delta";

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Vocabulary {
    /// The digest of the registries that the caller may read.
    digest: String,
    /// What the conversation was last told: a digest, `@` and the newest save that it was told of.
    told: Option<String>,
    /// Every entry that a save of the last days added, the newest save first.
    added: Vec<Added>,
    most: Most,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Added {
    /// The save, sortable as text.
    stamp: String,
    /// The entry as compact JSON.
    entry: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Most {
    entries: usize,
    chars: i64,
}

/// What a recall says of the vocabulary, and what the conversation has then been told.
struct Owed {
    block: Option<(J, i64)>,
    told: String,
}

/// The worker sends nothing for a caller without a conversation of its own.
pub fn admit(_asked: &Asked, sent: Option<&Value>) -> Result<Box<dyn Part>, Reason> {
    let sent: Option<Vocabulary> = rules(sent)?;
    Ok(Box::new(sent))
}

impl Part for Option<Vocabulary> {
    fn attach(&self, _recall: &Recall, draft: &mut Draft) -> Result<(), Reason> {
        let room = draft.limit - draft.used;
        let Some(vocabulary) = self.as_ref().filter(|_| room > 0) else { return Ok(()) };
        let Some(Owed { block, told }) = vocabulary.owed(room)? else { return Ok(()) };
        let chars = block.as_ref().map_or(0, |(_, chars)| *chars);
        draft.intents.push(J::obj([
            ("kind", J::str("claim")),
            ("scope", J::str(KEY)),
            ("value", J::str(told)),
            ("previous", vocabulary.told.as_ref().map_or(J::Null, |told| J::str(told.as_str()))),
            // What a lost claim takes back from the reply: the block and the characters counted for it.
            ("block", if block.is_some() { J::str(KEY) } else { J::Null }),
            ("chars", J::Int(chars)),
        ]));
        let Some((block, chars)) = block else { return Ok(()) };
        draft.used += chars;
        draft.put(KEY, block)
    }
}

impl Vocabulary {
    /// `vocabulary_delta.pending`: None when nothing changed, and when only a larger packet could hold the first entry.
    fn owed(&self, room: i64) -> Result<Option<Owed>, Reason> {
        let told = self.told.as_deref().unwrap_or("");
        let (digest, through) = told.split_once('@').unwrap_or((told, ""));
        if digest == self.digest {
            return Ok(None);
        }
        let added: Vec<&Added> = self.added.iter().filter(|one| one.stamp.as_str() > through).collect();
        let newest = added.first().map_or(through, |one| one.stamp.as_str());
        let block = self.fit(&added, room.min(self.most.chars))?;
        // Python also records a change that has no entry to name, or one that no packet could ever hold.
        if block.is_none() && !added.is_empty() && room < self.most.chars {
            return Ok(None);
        }
        Ok(Some(Owed { block, told: format!("{}@{newest}", self.digest) }))
    }

    /// The newest whole entries that fit, with a count of the others (`vocabulary_delta._fit`).
    fn fit(&self, added: &[&Added], room: i64) -> Result<Option<(J, i64)>, Reason> {
        let mut fitted = None;
        let mut entries = Vec::new();
        for one in added.iter().take(self.most.entries) {
            entries.push(J::from_compact(&one.entry).ok_or(Reason::BadFrame)?);
            let mut block = vec![("entries".to_owned(), J::Arr(entries.clone()))];
            if added.len() > entries.len() {
                block.push(("more".to_owned(), J::Int((added.len() - entries.len()) as i64)));
            }
            let block = J::Obj(block);
            let mut text = String::new();
            block.write_compact(&mut text, false);
            let chars = text.chars().count() as i64;
            if chars > room {
                break;
            }
            fitted = Some((block, chars));
        }
        Ok(fitted)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn told(told: Option<&str>, stamps: &[&str], room: i64) -> Option<(Option<String>, String)> {
        let added = stamps
            .iter()
            .map(|stamp| Added { stamp: (*stamp).to_owned(), entry: format!(r#"{{"key":"{stamp}"}}"#) })
            .collect();
        let vocabulary = Vocabulary {
            digest: "new".to_owned(),
            told: told.map(str::to_owned),
            added,
            most: Most { entries: 2, chars: 60 },
        };
        let Owed { block, told } = vocabulary.owed(room).unwrap()?;
        let block = block.map(|(block, _)| {
            let mut text = String::new();
            block.write_compact(&mut text, false);
            text
        });
        Some((block, told))
    }

    /// A wrong claim tells a conversation the same entries again, or never tells it of some.
    #[test]
    fn a_conversation_is_told_of_the_saves_after_the_last_one_it_was_told_of() {
        let block = |text: &str| Some(text.to_owned());
        assert_eq!(told(Some("new@1"), &["2"], 99), None);
        assert_eq!(told(None, &["2", "1"], 99), Some((block(r#"{"entries":[{"key":"2"},{"key":"1"}]}"#), "new@2".into())));
        assert_eq!(told(Some("old@1"), &["2", "1"], 99), Some((block(r#"{"entries":[{"key":"2"}]}"#), "new@2".into())));
        assert_eq!(
            told(Some("old@"), &["4", "3", "2"], 99),
            Some((block(r#"{"entries":[{"key":"4"},{"key":"3"}],"more":1}"#), "new@4".into()))
        );
        // Room for one entry and the count of the others.
        assert_eq!(told(None, &["2", "1"], 36), Some((block(r#"{"entries":[{"key":"2"}],"more":1}"#), "new@2".into())));
        // A packet too small for one entry leaves the conversation as it is. No entry at all is a change that it heard of.
        assert_eq!(told(None, &["2"], 20), None);
        assert_eq!(told(Some("old@2"), &["2"], 20), Some((None, "new@2".into())));
        assert_eq!(told(None, &[], 99), Some((None, "new@".into())));
        // An entry that no block could hold is not asked for again.
        let long = "9".repeat(60);
        assert_eq!(told(None, &[&long], 60), Some((None, format!("new@{long}"))));
    }
}
