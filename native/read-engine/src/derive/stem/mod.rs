//! The Snowball stemmers of `bm25.stem_word`, ported from the Python package that the worker runs.
//!
//! The four language files are generated (`tools/port_stemmers.py`). This file is the runtime they call:
//! `snowballstemmer.basestemmer`, method by method, over a word as code points.

mod armenian;
mod english;
mod greek;
mod russian;

/// The version of `snowballstemmer` that the language files were translated from: another one may stem otherwise.
pub const VERSION: &str = "3.1.0";

/// The languages that `bm25._get_stemmer` is asked for.
#[derive(Clone, Copy, PartialEq, Eq, Hash)]
pub enum Language {
    English,
    Russian,
    Greek,
    Armenian,
}

pub struct Among {
    s: &'static [char],
    parent: i32,
    result: i32,
}

/// One word being stemmed. `ints` and `flags` are the script's own variables.
#[derive(Default)]
pub struct Env {
    current: Vec<char>,
    cursor: i32,
    limit: i32,
    limit_backward: i32,
    bra: i32,
    ket: i32,
    ints: [i32; 4],
    flags: [bool; 4],
}

pub fn stem(language: Language, word: &str) -> String {
    let current: Vec<char> = word.chars().collect();
    let limit = current.len() as i32;
    let mut e = Env { current, limit, ket: limit, ..Env::default() };
    match language {
        Language::English => english::stem(&mut e),
        Language::Russian => russian::stem(&mut e),
        Language::Greek => greek::stem(&mut e),
        Language::Armenian => armenian::stem(&mut e),
    };
    e.current.into_iter().collect()
}

impl Env {
    fn at(&self, index: i32) -> char {
        self.current[index as usize]
    }

    fn in_grouping(&mut self, s: &[char]) -> bool {
        let found = self.cursor < self.limit && s.contains(&self.at(self.cursor));
        self.cursor += found as i32;
        found
    }

    fn in_grouping_b(&mut self, s: &[char]) -> bool {
        let found = self.cursor > self.limit_backward && s.contains(&self.at(self.cursor - 1));
        self.cursor -= found as i32;
        found
    }

    fn out_grouping_b(&mut self, s: &[char]) -> bool {
        let found = self.cursor > self.limit_backward && !s.contains(&self.at(self.cursor - 1));
        self.cursor -= found as i32;
        found
    }

    /// Move on to the next letter outside `s`; false at the limit.
    fn go_in_grouping(&mut self, s: &[char]) -> bool {
        while self.cursor < self.limit && s.contains(&self.at(self.cursor)) {
            self.cursor += 1;
        }
        self.cursor < self.limit
    }

    fn go_out_grouping(&mut self, s: &[char]) -> bool {
        while self.cursor < self.limit && !s.contains(&self.at(self.cursor)) {
            self.cursor += 1;
        }
        self.cursor < self.limit
    }

    fn go_out_grouping_b(&mut self, s: &[char]) -> bool {
        while self.cursor > self.limit_backward && !s.contains(&self.at(self.cursor - 1)) {
            self.cursor -= 1;
        }
        self.cursor > self.limit_backward
    }

    fn eq_s_b(&mut self, s: &[char]) -> bool {
        let start = self.cursor - s.len() as i32;
        let found = start >= self.limit_backward && self.current[start as usize..self.cursor as usize] == *s;
        if found {
            self.cursor = start;
        }
        found
    }

    /// The longest entry of `v` that starts at the cursor: `v` is sorted, and `parent` is its longest proper prefix.
    fn find_among(&mut self, v: &[Among]) -> i32 {
        let (c, limit) = (self.cursor as usize, self.limit as usize);
        self.search(v, |e, w, common| {
            for (i, &letter) in w.iter().enumerate().skip(*common) {
                if c + i == limit {
                    return -1;
                }
                let diff = e.current[c + i] as i32 - letter as i32;
                if diff != 0 {
                    return diff;
                }
                *common += 1;
            }
            0
        }, 1)
    }

    /// `find_among` backwards: the entries are compared from their last letter.
    fn find_among_b(&mut self, v: &[Among]) -> i32 {
        let (c, back) = (self.cursor as usize, self.limit_backward as usize);
        self.search(v, |e, w, common| {
            for i in (0..w.len() - *common).rev() {
                if c - *common == back {
                    return -1;
                }
                let diff = e.current[c - 1 - *common] as i32 - w[i] as i32;
                if diff != 0 {
                    return diff;
                }
                *common += 1;
            }
            0
        }, -1)
    }

    fn search(&mut self, v: &[Among], compare: impl Fn(&Env, &[char], &mut usize) -> i32, direction: i32) -> i32 {
        let (mut i, mut j) = (0usize, v.len());
        let (mut common_i, mut common_j) = (0usize, 0usize);
        let mut first_key_inspected = false;
        let start = self.cursor;
        loop {
            let k = i + ((j - i) >> 1);
            let mut common = common_i.min(common_j);
            if compare(self, v[k].s, &mut common) < 0 {
                j = k;
                common_j = common;
            } else {
                i = k;
                common_i = common;
            }
            if j - i <= 1 {
                if i > 0 || j == i || first_key_inspected {
                    break;
                }
                first_key_inspected = true;
            }
        }
        loop {
            let w = &v[i];
            if common_i >= w.s.len() {
                self.cursor = start + direction * w.s.len() as i32;
                return w.result;
            }
            if w.parent < 0 {
                return 0;
            }
            i = w.parent as usize;
        }
    }

    fn replace_s(&mut self, bra: i32, ket: i32, s: &[char]) -> i32 {
        let adjustment = s.len() as i32 - (ket - bra);
        self.current.splice(bra as usize..ket as usize, s.iter().copied());
        self.limit += adjustment;
        if self.cursor >= ket {
            self.cursor += adjustment;
        } else if self.cursor > bra {
            self.cursor = bra;
        }
        adjustment
    }

    fn slice_from(&mut self, s: &[char]) {
        self.replace_s(self.bra, self.ket, s);
        self.ket = self.bra + s.len() as i32;
    }

    fn slice_del(&mut self) {
        self.slice_from(&[]);
    }

    fn insert(&mut self, bra: i32, ket: i32, s: &[char]) {
        let adjustment = self.replace_s(bra, ket, s);
        if bra <= self.bra {
            self.bra += adjustment;
        }
        if bra <= self.ket {
            self.ket += adjustment;
        }
    }
}
