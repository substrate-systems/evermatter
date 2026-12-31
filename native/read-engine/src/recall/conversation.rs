//! What was said before the turn, as its caller tells it (`working_set_conversation.py`). The focus is a second part of
//! the turn. An earlier message only says which of the anchors that the turn reaches is meant, or what a turn that only
//! points back is about.

use std::collections::{HashMap, HashSet};

use serde::Deserialize;

use crate::protocol::Reason;

use super::leads::Basis;
use super::resolve::{candidates, resolve, Candidate, Evidence, Lanes, Status};
use super::turn::{Language, Turn};

/// Whose words reached an anchor (`ORIGIN_TURN` and the others).
pub const TURN: &str = "turn";
const FOCUS: &str = "focus";
const BOTH: &str = "turn_and_focus";
pub const EARLIER: &str = "conversation";

/// The conversation within its bounds and without credentials, as `read_engine_recall_state._conversation` sends it.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Conversation {
    pub focus: String,
    /// The messages that are read, each with whether the user wrote it. Those of one writer stand newest first.
    entries: Vec<(bool, String)>,
    refs: HashSet<String>,
    /// How it was cut (`generation.conversation`).
    pub state: String,
}

/// Whose words reached the anchors that the turn did not reach alone, by each anchor's reference and its page.
pub struct Origins {
    marks: HashMap<String, &'static str>,
    /// Whose words reached every other one.
    other: &'static str,
}

impl Origins {
    fn mark(&mut self, item: &Candidate, origin: &'static str) {
        self.marks.insert(item.reference().to_owned(), origin);
        if !item.row.path.is_empty() {
            self.marks.insert(item.row.path.clone(), origin);
        }
    }

    /// `_label_origins`.
    pub fn of(&self, reference: &str, path: &str) -> &'static str {
        self.marks.get(reference).or_else(|| self.marks.get(path)).copied().unwrap_or(self.other)
    }
}

/// What the conversation adds to a turn.
pub struct Heard<'a> {
    pub reached: Vec<Candidate<'a>>,
    pub origins: Origins,
    /// The words that the resolver reads: the turn's, and the focus's behind a break that no phrase spans. An agent
    /// that asks for its focus alone gets the focus's.
    pub words: Vec<String>,
    pub earlier: Vec<Earlier<'a>>,
}

/// An earlier message of the user, with what it reaches alone. The newest comes first.
pub type Earlier<'a> = (Turn, Vec<Candidate<'a>>);

impl Conversation {
    /// The focus as a turn of its own.
    pub fn focus(&self, language: &Language) -> Result<Option<Turn>, Reason> {
        if self.focus.is_empty() { Ok(None) } else { language.analyse(&self.focus).map(Some) }
    }

    /// Every phrase that the turn, the focus and the earlier messages say (`working_set_resolve._turn_phrases`).
    pub fn phrases(&self, turn: &Turn, language: &Language) -> Result<HashSet<String>, Reason> {
        let mut phrases = HashSet::new();
        let mut take = |said: &Turn| {
            let plain = said.tokens.iter().map(|word| language.unpossessed(word).to_owned());
            phrases.extend(said.phrases.iter().chain(&said.embedded).chain(&said.tokens).cloned().chain(plain));
        };
        take(turn);
        if let Some(focus) = self.focus(language)? {
            take(&focus);
        }
        for (_, text) in &self.entries {
            take(&language.analyse(text)?);
        }
        Ok(phrases)
    }

    /// `apply`: join the focus and the earlier messages to what the turn reaches. Without a turn, the focus stands alone.
    pub fn heard<'a>(
        &self,
        basis: &Basis<'a>,
        turn: Option<&Turn>,
        focus: Option<&Turn>,
        reached: Vec<Candidate<'a>>,
    ) -> Result<Heard<'a>, Reason> {
        let words = turn.map(|turn| turn.tokens.clone()).unwrap_or_default();
        let origins = Origins { marks: HashMap::new(), other: if turn.is_some() { TURN } else { FOCUS } };
        let mut heard = Heard { reached, origins, words, earlier: Vec::new() };
        if let Some(focus) = focus {
            let known: HashMap<&str, usize> =
                heard.reached.iter().enumerate().map(|(at, item)| (item.row.id.as_str(), at)).collect();
            for mut item in worded(basis, focus, basis.claimed(focus))? {
                let named = item.evidence.of(Evidence::NAMING);
                if named == Evidence::default() {
                    continue;
                }
                if let Some(&at) = known.get(item.row.id.as_str()) {
                    let both = heard.reached[at].evidence.has(Evidence::CONTACT);
                    heard.origins.mark(&item, if both { BOTH } else { FOCUS });
                    heard.reached[at].join(item, named);
                } else {
                    heard.origins.mark(&item, FOCUS);
                    item.evidence = named;
                    item.segment = FOCUS;
                    heard.reached.push(item);
                }
            }
            // No token is this one, so no phrase spans the two texts (`SEGMENT_BREAK`).
            heard.words.extend(turn.map(|_| "\0".to_owned()));
            heard.words.extend_from_slice(&focus.tokens);
        }
        let mut named: HashSet<String> = heard
            .reached
            .iter()
            .filter(|item| self.refs.contains(item.reference()) || self.refs.contains(&item.row.path))
            .map(|item| item.row.id.clone())
            .collect();
        for (user, text) in &self.entries {
            let said = basis.language.analyse(text)?;
            let reached = recalled(basis, &said)?;
            let names = Evidence::EXACT_ALIAS.and(Evidence::LEXICAL_OVERLAP);
            named.extend(reached.iter().filter(|item| item.evidence.has(names)).map(|item| item.row.id.clone()));
            if *user {
                heard.earlier.push((said, reached));
            }
        }
        for item in heard.reached.iter_mut().filter(|item| named.contains(&item.row.id)) {
            item.evidence = item.evidence.and(Evidence::CONVERSATION);
        }
        heard.reached.sort_by(|one, other| one.order().cmp(&other.order()));
        Ok(heard)
    }
}

/// What a turn is about that only points back (`carry` and `may_carry`): the subjects of the newest message that has any,
/// as long as the turn says no more of each than its name and what to do. The first value says whether they are one
/// subject and no question.
pub fn carried<'a>(
    basis: &Basis<'a>,
    turn: &Turn,
    earlier: Vec<Earlier<'a>>,
) -> Result<(bool, Vec<Candidate<'a>>), Reason> {
    for (said, reached) in earlier {
        let resolution = resolve(reached, &said.tokens, &said, basis.language, basis.rules.resolution())?;
        let mut found = resolution.anchors;
        found.retain(|item| item.status == Status::Resolved);
        if found.is_empty() {
            continue;
        }
        for item in &found {
            if !basis.language.licenses(turn, &item.row.title)? {
                return Ok((false, Vec::new()));
            }
        }
        return Ok((found.len() == 1 && resolution.status == "resolved", found));
    }
    Ok((false, Vec::new()))
}

/// What an earlier message reaches. Python reads such a message by its words alone: neither the links between the pages
/// nor a question word that calls for a kind of page says anything there.
fn recalled<'a>(basis: &Basis<'a>, said: &Turn) -> Result<Vec<Candidate<'a>>, Reason> {
    let mut reached = worded(basis, said, None)?;
    for item in &mut reached {
        item.evidence = item.evidence.without(Evidence::CATEGORY_MATCH).without(Evidence::GRAPH_CORROBORATION);
    }
    reached.retain(|item| item.evidence != Evidence::default());
    reached.sort_by(|one, other| one.order().cmp(&other.order()));
    Ok(reached)
}

/// The anchors that a text reaches by its words alone. An earlier message brings no `claimed` collection.
fn worded<'a>(basis: &Basis<'a>, said: &Turn, claimed: Option<&str>) -> Result<Vec<Candidate<'a>>, Reason> {
    let lanes = Lanes {
        near: HashSet::new(),
        found: HashSet::new(),
        used: HashSet::new(),
        claimed,
        without: &mut |_, _| Ok(HashSet::new()),
    };
    candidates(said, basis.anchors, basis.names, basis.language, basis.rules.resolution(), lanes)
}
