//! A ranked lane whose rows can score almost alike, and what stays open in it.
//!
//! The worker and this engine compute one score with different rounding, and the worker leaves equal scores in no
//! particular order. So the places of such rows are not known here. A lane says for each page which places it can
//! hold, and `Contest` compares two pages at their worst and best places: the reply is served only when no order
//! of these rows changes it.

use std::collections::{HashMap, HashSet};

use crate::protocol::Reason;
use crate::resident::matrix::Row;

use super::parents::{self, Parents};
use super::rank::{self, Scored};

/// Rows this close can stand in either order: the worker's own bound for a vector is 1e-6 (design D6).
pub const NEAR: f32 = 1.0e-6;

/// A lane: its pages in one of the possible orders, best first, each with its best row.
#[derive(Clone, Debug, Default)]
pub struct Lane {
    pub ranking: Vec<String>,
    pub best: HashMap<String, (i64, f32)>,
    /// The first and the last place, from 0, of a page that shares its places with others.
    spans: HashMap<String, (usize, usize)>,
    /// Every row that can be the best one of a page that holds several alike.
    alike: HashMap<String, Vec<i64>>,
    /// The pages that share the lane's end, of which not all fit.
    edge: HashSet<String>,
}

impl Lane {
    /// The lane over the best `most` of `rows`, which are sorted best first, with at most `depth` pages.
    pub fn new(rows: &[Row], most: usize, depth: usize) -> Lane {
        let mut lane = Lane::default();
        let mut taken = 0;
        for group in rows.chunk_by(|one, next| one.score - next.score <= NEAR) {
            let (first, room) = (lane.ranking.len(), most.saturating_sub(taken));
            if room == 0 || first >= depth {
                break;
            }
            taken += group.len();
            let mut fresh: Vec<&str> = Vec::new();
            for (at, row) in group.iter().enumerate() {
                if lane.best.contains_key(&*row.path) && !fresh.contains(&&*row.path) {
                    continue;
                }
                if !fresh.contains(&&*row.path) {
                    fresh.push(&row.path);
                    if at < room && lane.ranking.len() < depth {
                        lane.ranking.push(row.path.to_string());
                        lane.best.insert(row.path.to_string(), (row.chunk, row.score));
                    }
                }
                lane.alike.entry(row.path.to_string()).or_default().push(row.chunk);
            }
            if first + fresh.len() > depth || (group.len() > room && !fresh.is_empty()) {
                lane.edge.extend(fresh.into_iter().map(str::to_owned));
            } else if fresh.len() > 1 {
                let places = (first, lane.ranking.len() - 1);
                lane.spans.extend(fresh.into_iter().map(|path| (path.to_owned(), places)));
            }
        }
        lane.alike.retain(|_, rows| rows.len() > 1);
        lane
    }

    /// Whether some page could hold another place.
    pub fn open(&self) -> bool {
        !self.spans.is_empty() || !self.edge.is_empty()
    }

    /// The lane with each part and frame of a Source as that Source.
    pub fn collapse(&self, parents: &mut Parents) -> Result<Lane, Reason> {
        let mut best = self.best.clone();
        let standing = parents.standings(&self.ranking, |page, parent| parents::give(&mut best, page, parent))?;
        let mut lane = Lane { best, alike: self.alike.clone(), ..Lane::default() };
        // Pages that shared their places still do, among those that are left.
        let places = |at: usize| {
            let path = &self.ranking[at];
            if self.edge.contains(path) { None } else { Some(self.spans.get(path).map_or((at, at), |span| *span)) }
        };
        for group in standing.chunk_by(|(one, _), (next, _)| places(*one) == places(*next)) {
            let first = lane.ranking.len();
            for (at, path) in group {
                if places(*at).is_none() {
                    lane.edge.insert(path.clone());
                } else if group.len() > 1 {
                    lane.spans.insert(path.clone(), (first, first + group.len() - 1));
                }
                lane.ranking.push(path.clone());
            }
        }
        let edge: Vec<String> = self.edge.iter().cloned().collect();
        for (_, path) in parents.standings(&edge, |_, _| {})? {
            if !lane.ranking.contains(&path) {
                lane.edge.insert(path);
            }
        }
        Ok(lane)
    }

    /// The best and the worst place that `path` can hold. No worst place when it can also be missing.
    fn places(&self, path: &str) -> (Option<usize>, Option<usize>) {
        if self.edge.contains(path) {
            return (Some(self.sure()), None);
        }
        if let Some((first, last)) = self.spans.get(path) {
            return (Some(*first), Some(*last));
        }
        let at = self.ranking.iter().position(|held| held == path);
        (at, at)
    }

    /// How many pages the lane holds in every order.
    fn sure(&self) -> usize {
        self.ranking.iter().take_while(|path| !self.edge.contains(*path)).count()
    }

    /// Whether `path` can be missing from the lane.
    pub fn unsure(&self, path: &str) -> bool {
        self.edge.contains(path)
    }

    /// The pages that can be missing from the lane, held or not.
    pub fn edge(&self) -> impl Iterator<Item = &String> {
        self.edge.iter()
    }

    /// The pages that can lead the lane.
    pub fn leads(&self) -> impl Iterator<Item = &String> {
        let absent = self.edge.iter().filter(|path| !self.ranking.contains(path));
        self.ranking.iter().chain(absent).filter(|path| self.places(path).0 == Some(0))
    }

    /// The groups of places that the lane's first `count` pages share, or None when the cut falls inside one.
    pub fn shared(&self, count: usize) -> Option<Vec<std::ops::Range<usize>>> {
        let mut groups = Vec::new();
        for (at, path) in self.ranking.iter().take(count).enumerate() {
            match self.places(path) {
                (_, Some(last)) if last >= count => return None,
                (_, None) => return None,
                (Some(first), Some(last)) if first == at && last > first => groups.push(first..last + 1),
                _ => {}
            }
        }
        Some(groups)
    }

    /// The rows that can be the best one of `path`.
    pub fn rows(&self, path: &str) -> Vec<i64> {
        let own = self.best.get(path).map(|(row, _)| *row);
        self.alike.get(path).cloned().unwrap_or_else(|| own.into_iter().collect())
    }
}

/// Every page that lanes rank, compared at the best and the worst places that it can hold.
pub struct Contest<'a> {
    /// The lanes in the order of `rank::LANES`: one that can be open, or a fixed one.
    pub lanes: [Held<'a>; rank::LANES.len()],
    pub weights: &'a [f64],
    pub config: &'a rank::Config,
}

pub enum Held<'a> {
    Open(&'a Lane),
    Fixed(HashMap<&'a str, usize>),
}

impl<'a> Held<'a> {
    pub fn fixed(lane: &'a [String]) -> Held<'a> {
        let mut places = HashMap::new();
        for (at, path) in lane.iter().enumerate() {
            places.entry(path.as_str()).or_insert(at);
        }
        Held::Fixed(places)
    }

    fn places(&self, path: &str) -> (Option<usize>, Option<usize>) {
        match self {
            Held::Open(lane) => lane.places(path),
            Held::Fixed(places) => (places.get(path).copied(), places.get(path).copied()),
        }
    }
}

/// The least and the most that a page can score.
#[derive(Clone, Copy, Debug)]
pub struct Bounds {
    pub low: f64,
    pub high: f64,
}

impl Contest<'_> {
    pub fn open(&self) -> bool {
        self.lanes.iter().any(|lane| matches!(lane, Held::Open(lane) if lane.open()))
    }

    /// Whether `path` can be missing from a lane that ranks it here.
    pub fn unsure(&self, path: &str) -> bool {
        self.lanes.iter().any(|lane| matches!(lane, Held::Open(lane) if lane.unsure(path)))
    }

    /// The pages of a fusion, and those that a lane could hold in its stead.
    pub fn pages(&self, fused: &Scored) -> Vec<String> {
        let mut pages: Vec<String> = fused.iter().map(|(path, _)| path.clone()).collect();
        let known: HashSet<&String> = pages.iter().collect();
        let mut more = Vec::new();
        for lane in &self.lanes {
            if let Held::Open(lane) = lane {
                more.extend(lane.edge.iter().filter(|path| !known.contains(*path)).cloned());
            }
        }
        more.sort();
        more.dedup();
        pages.extend(more);
        pages
    }

    /// `path`'s score at its worst and at its best places, by the sum that `rank::fuse` forms.
    pub fn bounds(&self, path: &str) -> Bounds {
        let mut bounds = Bounds { low: 0.0, high: 0.0 };
        for (lane, weight) in self.lanes.iter().zip(self.weights) {
            let (best, worst) = lane.places(path);
            if let Some(at) = worst {
                bounds.low += rank::vote(*weight, at, self.config);
            }
            if let Some(at) = best {
                bounds.high += rank::vote(*weight, at, self.config);
            }
        }
        bounds
    }
}

/// Whether the first page comes before the other in every order.
pub fn beats(one: (&str, Bounds), other: (&str, Bounds)) -> bool {
    one.1.low > other.1.high || (one.1.low == other.1.high && one.0 < other.0)
}

#[cfg(test)]
mod tests {
    use std::sync::Arc;

    use super::*;

    fn row(path: &str, chunk: i64, score: f32) -> Row {
        Row { path: Arc::from(path), chunk, score }
    }

    fn places(lane: &Lane) -> Vec<(&str, Option<usize>, Option<usize>)> {
        let mut pages: Vec<&str> = lane.ranking.iter().chain(&lane.edge).map(String::as_str).collect();
        pages.sort();
        pages.dedup();
        pages.into_iter().map(|path| (path, lane.places(path).0, lane.places(path).1)).collect()
    }

    /// Two rows that differ by a rounding error stand in one order here and in the other in the worker, and a cut
    /// between two of them leaves one out.
    #[test]
    fn a_lane_knows_the_places_that_pages_alike_can_hold() {
        let rows = [row("a", 0, 0.9), row("b", 0, 0.9 - 5.0e-7), row("a", 1, 0.8), row("c", 0, 0.5), row("d", 0, 0.5)];
        let first = [("a", Some(0), Some(1)), ("b", Some(0), Some(1))];
        let whole = Lane::new(&rows, 9, 9);
        assert_eq!(places(&whole), [first[0], first[1], ("c", Some(2), Some(3)), ("d", Some(2), Some(3))]);
        assert_eq!(whole.leads().collect::<Vec<_>>(), ["a", "b"]);
        assert_eq!((whole.shared(1), whole.shared(2), whole.shared(9)), (None, Some(vec![0..2]), Some(vec![0..2, 2..4])));
        for cut in [Lane::new(&rows, 4, 9), Lane::new(&rows, 9, 3)] {
            assert_eq!(places(&cut), [first[0], first[1], ("c", Some(2), None), ("d", Some(2), None)]);
            assert_eq!(cut.ranking, ["a", "b", "c"]);
        }
        // A second row of a page that the lane holds changes nothing.
        assert!(!Lane::new(&[row("a", 0, 0.9), row("a", 1, 0.5), row("b", 0, 0.5)], 9, 9).open());
        assert!(!Lane::new(&rows[..3], 9, 9).unsure("a"));
    }

    /// The best chunk decides which text a hit shows, so two chunks of a page that score alike are both named.
    #[test]
    fn a_page_with_two_best_chunks_names_both() {
        let lane = Lane::new(&[row("a", 3, 0.5), row("a", 7, 0.5), row("a", 9, 0.4)], 9, 9);
        assert_eq!((lane.open(), lane.rows("a")), (false, vec![3, 7]));
    }

    /// A page wins only when its worst place still beats the other's best one.
    #[test]
    fn a_page_beats_another_in_every_order_or_not_at_all() {
        let lane = Lane::new(&[row("a", 0, 0.9), row("b", 0, 0.9), row("c", 0, 0.8)], 9, 9);
        let words: Vec<String> = ["a", "c"].map(str::to_owned).to_vec();
        let config = rank::tests::config();
        let none: Vec<String> = Vec::new();
        let contest = Contest {
            lanes: [Held::Open(&lane), Held::fixed(&words), Held::fixed(&none), Held::fixed(&none), Held::fixed(&none), Held::fixed(&none)],
            weights: &[1.0; rank::LANES.len()],
            config: &config,
        };
        let wins = |one, other| beats((one, contest.bounds(one)), (other, contest.bounds(other)));
        assert!(wins("a", "b") && wins("a", "c") && wins("c", "b") && !wins("b", "c"));
        let bounds = contest.bounds("a");
        assert_eq!((bounds.low, bounds.high), (1.0 / 62.0 + 1.0 / 61.0, 1.0 / 61.0 + 1.0 / 61.0));
    }
}
