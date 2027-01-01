//! Word boundaries inside a token (`working_set_resolve.embedded_words`).

use super::{letter, Sent, Turn};
use crate::recall::tokens::{glued, whole};
use std::collections::BTreeSet;

fn kana(c: char) -> bool {
    ('\u{3040}'..='\u{309f}').contains(&c)
}

/// Each maximal run with the same class, including the gaps between unspaced scripts.
fn segments<T: Eq>(text: &str, class: impl Fn(char) -> T) -> impl Iterator<Item = (T, &str)> {
    let mut rest = text;
    std::iter::from_fn(move || {
        let first = class(rest.chars().next()?);
        let end = rest.find(|c| class(c) != first).unwrap_or(rest.len());
        let (part, tail) = rest.split_at(end);
        rest = tail;
        Some((first, part))
    })
}

impl Sent {
    pub(super) fn embedded(&self, tokens: &[String]) -> BTreeSet<String> {
        let mut words = BTreeSet::new();
        for token in tokens.iter().filter(|word| !whole(word)) {
            let mut add = |piece: &str| {
                let word = piece.trim_matches(['\'', '-']);
                if word != token && word.chars().filter(|&c| !kana(c)).nth(1).is_some() && word.chars().any(letter) {
                    words.insert(word.to_owned());
                }
            };
            for (class, run) in segments(token, glued) {
                if class == Some("cjk") {
                    self.stretches(run, &mut add);
                } else {
                    add(run);
                }
            }
        }
        words
    }

    fn stretches(&self, run: &str, mut add: impl FnMut(&str)) {
        let leading = |text: &str| self.particles.iter().find(|p| text.starts_with(p.as_str()));
        // A particle may itself belong to a name. Keep the uncut spelling until a whole run marks an edge.
        let (mut full, mut stretch, mut end) = (0, 0, 0);
        for (is_kana, part) in segments(run, kana) {
            let start = end;
            end += part.len();
            if !is_kana {
                continue;
            }
            if self.filler.contains(part) || self.particles.iter().any(|p| p == part) {
                add(&run[stretch..start]);
                add(&run[full..start]);
                full = end;
                stretch = end;
                continue;
            }
            if full < start {
                for (cut, _) in part.char_indices().skip(1) {
                    if leading(&part[cut..]).is_some() {
                        add(&run[full..start + cut]);
                    }
                }
            }
            if stretch < start {
                if let Some(particle) = leading(part) {
                    add(&run[stretch..start]);
                    stretch = start + particle.len();
                }
            }
        }
        add(&run[stretch..]);
        add(&run[full..]);
    }
}

impl Turn {
    /// `_consumed_embedded_words`: a name may also occur free of a longer spelling, even in the same token.
    pub fn consumed_heads(&self, named: impl Fn(&str) -> bool) -> BTreeSet<String> {
        let matched: Vec<_> = self.embedded.iter().filter(|word| named(word)).collect();
        let mut consumed = BTreeSet::new();
        for word in &self.embedded {
            if self.tokens.contains(word) || self.phrases.contains(word) {
                continue;
            }
            let wider: Vec<_> = matched.iter().copied().filter(|other| *other != word && other.contains(word)).collect();
            if wider.is_empty() {
                continue;
            }
            let covered = |token: &String| {
                let mut end = 0;
                for (start, _) in token.char_indices() {
                    let rest = &token[start..];
                    for other in &wider {
                        if rest.starts_with(other.as_str()) {
                            end = end.max(start + other.len());
                        }
                    }
                    if rest.starts_with(word) && start + word.len() > end {
                        return false;
                    }
                }
                true
            };
            // Every embedded word is a slice of a token, so it has at least one occurrence.
            if self.tokens.iter().all(covered) {
                consumed.insert(word.clone());
            }
        }
        consumed
    }
}
