//! The owner's skills and Records collections, which a recall lists whatever its turn is (`skills_context`). Only an item
//! that the listing had no room for follows the turn.

use std::collections::{BTreeSet, HashSet};

use serde::Deserialize;
use serde_json::Value;

use crate::json::J;
use crate::protocol::Reason;
use crate::recall::asked::Asked;
use crate::recall::catalogue::Offer;
use crate::recall::handed::{Reached, Touched};
use crate::recall::parts::{self, Draft, Part};
use crate::recall::{pyjson, Recall};
use crate::search::query::space;
use crate::sha256;

/// The most skills that a caller may say it has itself, and the longest name of one (`vault_skills`).
const NATIVE_MOST: usize = 200;
const NATIVE_LONGEST: usize = 128;

/// How a skill may be offered (`vault_skills.mode` and `offered_to_model`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Modes {
    /// The modes that keep a skill from being offered on its own, and the lifecycle classes that switch it off.
    withheld: HashSet<String>,
    off: HashSet<String>,
}

impl Modes {
    pub fn offers(&self, mode: &str, class: Option<&String>) -> bool {
        !class.is_some_and(|class| self.off.contains(class)) && !self.withheld.contains(mode)
    }
}

/// The skills that the owner wants in every recall (`skills_context.ALWAYS_MAX_CHARS`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Always {
    mode: String,
    /// The most characters of their lines, of the text of one, and what its summary has at least.
    lines: usize,
    text: usize,
    summary: usize,
    advice: String,
    /// Said where the lines have no room for all of them.
    more: String,
}

/// `read_engine_recall_work._skills`.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Rules {
    /// The most characters of the lines, of one summary, of the lines that follow the turn, and of the names.
    lines: usize,
    summary: usize,
    turn: usize,
    names: usize,
    /// The kinds of a skill and of a collection, each with the label that stands before its names.
    kinds: [(String, String); 2],
    advice: String,
    names_advice: String,
    always: Always,
    modes: Modes,
    /// The catalogue's rows may lack a skill that was written before this request.
    behind: bool,
}

pub struct Skills {
    rules: Rules,
    native: HashSet<String>,
}

/// One item that the owner may be offered.
struct Item<'a> {
    offer: &'a Offer,
    /// Its place in `Rules::kinds`.
    kind: usize,
    name: &'a str,
    summary: String,
    when: Option<String>,
}

pub fn admit(asked: &Asked, sent: Option<&Value>) -> Result<Box<dyn Part>, Reason> {
    let rules: Rules = parts::rules(sent)?;
    if rules.behind {
        return Err(Reason::SkillsBehind);
    }
    let native = match asked.given("native_skills") {
        None => HashSet::new(),
        Some(Value::Array(names)) => names
            .iter()
            .take(NATIVE_MOST)
            .filter_map(|name| name.as_str())
            .map(|name| name.trim_matches(space))
            .filter(|name| !name.is_empty() && length(name) <= NATIVE_LONGEST)
            .map(str::to_owned)
            .collect(),
        Some(_) => return Err(Reason::ArgsUnported),
    };
    Ok(Box::new(Skills { rules, native }))
}

impl Part for Skills {
    fn attach(&self, recall: &Recall, draft: &mut Draft) -> Result<(), Reason> {
        let rules = &self.rules;
        let (mut always, mut listed, mut unlisted) = (Vec::new(), Vec::new(), Vec::new());
        let (mut used, mut used_always, mut more) = (0, 0, false);
        for item in self.items(recall) {
            if self.marked(&item) {
                let text = rules.always.text;
                let left = text - length(&item.offer.when).min(text);
                let longer = Item {
                    summary: summary(&item.offer.description, left.max(rules.always.summary)),
                    ..self.skill(item.offer, item.name, text)
                };
                if fits(&mut used_always, length(&self.line(&longer)) + 1, rules.always.lines) {
                    always.push(longer);
                    continue;
                }
                more = true;
            }
            if fits(&mut used, length(&self.line(&item)) + 1, rules.lines) {
                listed.push(item);
            } else {
                unlisted.push(item);
            }
        }
        // An item without a line is still named, so that the agent knows everything that it may choose from.
        let named = self.named(&unlisted);
        let mut names = Vec::new();
        for (at, (kind, _)) in rules.kinds.iter().enumerate() {
            let of: Vec<J> =
                named.iter().filter(|(item, _)| unlisted[*item].kind == at).map(|(_, name)| J::str(name)).collect();
            if !of.is_empty() {
                names.push((kind.clone(), J::Arr(of)));
            }
        }
        let names = J::Obj(names);
        let omitted = J::Int((unlisted.len() - named.len()) as i64);
        let items = J::Arr(listed.iter().map(|item| self.served(item)).collect());
        let marked = J::Arr(always.iter().map(|item| self.served(item)).collect());
        let mut digested = vec![("items", items.clone()), ("names", names.clone()), ("omitted", omitted.clone())];
        if !always.is_empty() {
            digested.push(("always", marked.clone()));
        }
        let digested = J::obj(digested);
        let generation = sha256::hex_digest(pyjson::sorted_as_written(&digested)?.as_bytes())[..24].to_owned();
        let some = !(listed.is_empty() && named.is_empty() && always.is_empty());
        // A caller that holds exactly these items gets none of them again, but still those that follow its turn.
        let unchanged = some && recall.asked.token.skills.as_ref() == Some(&generation);
        let state = if unchanged { "unchanged" } else if some { "ready" } else { "empty" };
        let mut block = vec![
            ("state", J::str(state)),
            ("generation", J::str(generation)),
            ("items", if unchanged { J::Arr(Vec::new()) } else { items }),
            ("omitted", omitted),
        ];
        let mut delivered: Vec<&Item> = Vec::new();
        if some && !unchanged {
            if !named.is_empty() {
                block.push(("names", names));
            }
            block.push(("advice", J::str(&rules.advice)));
            if !named.is_empty() {
                block.push(("names_advice", J::str(&rules.names_advice)));
            }
            delivered.extend(listed.iter().chain(named.iter().map(|(at, _)| &unlisted[*at])));
        }

        // A caller that holds the list still gets these on every turn.
        if !always.is_empty() {
            block.push(("always", marked));
            let advice = &rules.always.advice;
            block.push(("always_advice", J::str(if more { format!("{advice} {}", rules.always.more) } else { advice.clone() })));
            delivered.extend(&always);
        }

        let mut turn = Vec::new();
        if !unlisted.is_empty() && rules.turn > 0 {
            let mut used = 0;
            let touched: BTreeSet<&String> = draft.held::<Touched>()?.0.iter().collect();
            let reached = &draft.held::<Reached>()?.pages;
            let (of_domains, rest): (Vec<&Item>, Vec<&Item>) =
                unlisted.iter().partition(|item| item.offer.domains.iter().any(|domain| touched.contains(domain)));
            for item in of_domains.into_iter().chain(rest.into_iter().filter(|item| reached.contains(&item.offer.path)))
            {
                if fits(&mut used, length(&self.line(item)) + 1, rules.turn) {
                    turn.push(item);
                }
            }
        }
        if !turn.is_empty() {
            block.push(("turn_items", J::Arr(turn.iter().map(|item| self.served(item)).collect())));
        }
        delivered.extend(turn);
        for item in delivered {
            let text =
                if item.summary.is_empty() { item.name.to_owned() } else { format!("{}: {}", item.name, item.summary) };
            super::record(recall, draft, &item.offer.path, &item.offer.reference, text)?;
        }
        draft.put("skills", J::obj(block))
    }
}

impl Skills {
    /// The items in the order of the listing: skills, then Records collections, each by name and path.
    fn items<'a>(&self, recall: &'a Recall) -> Vec<Item<'a>> {
        let rules = &self.rules;
        let records: HashSet<&str> =
            recall.anchors.rows.iter().filter(|row| row.kind == "collection").map(|row| row.path.as_str()).collect();
        let mut items: Vec<Item> = Vec::new();
        for offer in &recall.world.offers {
            let skill = !offer.skill.is_empty() && !self.native.contains(&offer.skill);
            if skill && rules.modes.offers(&offer.mode, offer.class.as_ref()) {
                items.push(self.skill(offer, &offer.skill, rules.summary));
            }
            if records.contains(offer.id.as_str()) {
                let summary = summary(&offer.description, rules.summary);
                items.push(Item { offer, kind: 1, name: &offer.title, summary, when: None });
            }
        }
        // A collection's page can be a skill too, and its place among the collections does not follow the skill's mode.
        items.sort_by_key(|item| {
            (item.kind, item.kind == 0 && !self.marked(item), item.name, &item.offer.path)
        });
        items
    }

    fn marked(&self, item: &Item) -> bool {
        item.kind == 0 && item.offer.mode == self.rules.always.mode
    }

    /// `_skill_item`.
    fn skill<'a>(&self, offer: &'a Offer, name: &'a str, most: usize) -> Item<'a> {
        let when = Some(&offer.when).filter(|when| !when.is_empty()).map(|when| clip(when, most));
        Item { offer, kind: 0, name, summary: summary(&offer.description, most), when }
    }

    fn served(&self, item: &Item) -> J {
        let mut served = vec![
            ("kind", J::str(&self.rules.kinds[item.kind].0)),
            ("name", J::str(item.name)),
            ("summary", J::str(&item.summary)),
            ("ref", J::str(&item.offer.reference)),
        ];
        served.extend(item.when.as_ref().map(|when| ("when", J::str(when))));
        J::obj(served)
    }

    /// `vault_skills.item_line`, whose length an item costs.
    fn line(&self, item: &Item) -> String {
        let mut line = format!("- {} {}", self.rules.kinds[item.kind].0, item.name);
        if !item.summary.is_empty() {
            line = format!("{line}: {}", item.summary);
        }
        if let Some(when) = &item.when {
            line = format!("{line} (when: {when})");
        }
        format!("{line} [{}]", item.offer.reference)
    }

    /// `_fit_names`: the items whose names fit, each by its place in `items`. The first name of a kind pays for the label
    /// too, and a kind after the first for a space.
    fn named(&self, items: &[Item]) -> Vec<(usize, String)> {
        let mut named: Vec<(usize, String)> = Vec::new();
        let mut open = BTreeSet::new();
        let mut used = 0;
        for (at, item) in items.iter().enumerate().filter(|_| self.rules.names > 0) {
            let name = collapsed(item.name);
            let label = length(&self.rules.kinds[item.kind].1) + 3 + usize::from(!open.is_empty());
            let cost = length(&name) + if open.contains(&item.kind) { 2 } else { label };
            if fits(&mut used, cost, self.rules.names) {
                open.insert(item.kind);
                named.push((at, name));
            }
        }
        named
    }
}

/// Whether `cost` still fits `most`, and is then taken.
fn fits(used: &mut usize, cost: usize, most: usize) -> bool {
    let room = *used + cost <= most;
    *used += if room { cost } else { 0 };
    room
}

fn length(text: &str) -> usize {
    text.chars().count()
}

/// `" ".join(text.split())`.
fn collapsed(text: &str) -> String {
    text.split(space).filter(|word| !word.is_empty()).collect::<Vec<_>>().join(" ")
}

/// `vault_skills.summary`: the first sentence.
fn summary(description: &str, most: usize) -> String {
    let text = collapsed(description);
    let end = text.match_indices(' ').map(|(at, _)| at).find(|at| text[..*at].ends_with(['.', '!', '?']));
    clip(&text[..end.unwrap_or(text.len())], most)
}

/// `vault_skills.clip`: the text cut at a whole word, and marked when it is cut.
fn clip(text: &str, most: usize) -> String {
    if length(text) <= most {
        return text.to_owned();
    }
    // The mark takes one character, and a space may stand where it goes.
    let end = |chars: usize| text.char_indices().nth(chars).map_or(text.len(), |(at, _)| at);
    let word = text[..end(most)].rfind(' ').filter(|at| *at > 0);
    format!("{}\u{2026}", text[..word.unwrap_or_else(|| end(most - 1))].trim_end_matches(space))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Catches a summary that stops within a word or a letter, or that runs past its room.
    #[test]
    fn a_summary_is_the_first_sentence_cut_at_a_word() {
        assert_eq!(summary("Use  when.\nThen stop.", 40), "Use when.");
        assert_eq!(summary("Version 1.2 of it", 40), "Version 1.2 of it");
        assert_eq!(clip("abc def", 7), "abc def");
        // The space stands exactly where the mark goes.
        assert_eq!(clip("abc def ghi", 8), "abc def\u{2026}");
        assert_eq!(clip("abc def ghi", 7), "abc\u{2026}");
        assert_eq!(clip("\u{e4}\u{e4}\u{e4}\u{e4}", 3), "\u{e4}\u{e4}\u{2026}");
    }
}
