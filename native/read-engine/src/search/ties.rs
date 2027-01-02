//! A ranked lane whose rows can score almost alike, and what stays open in it.
//!
//! The worker and this engine compute one score with different rounding, and the worker leaves equal scores in no
//! particular order. So the places of such rows are not known here. A lane says for each page which places it can
//! hold, and `Contest` compares two pages at their worst and best places: the reply is served only when no order
//! of these rows changes it.
//!
//! That holds for copies of one text too, and for pages that share a title, since the first row of a page can be its
//! title alone: one stored vector does not even get one score in the worker, whose sum depends on the place of the row.
//!
//! A filter that most pages pass makes the lane as long as the store. Far down in it a place hardly changes a page's
//! score, so such a page has every place that its rounded score allows (`Lane::rough`).

use std::cell::OnceCell;
use std::collections::{HashMap, HashSet};

use crate::protocol::Reason;
use crate::resident::matrix::{Row, ROUNDING};

use super::parents::{self, Parents};
use super::rank::{self, Scored};

/// Rows this close can stand in either order: the worker's own bound for a vector is 1e-6 (design D6).
pub const NEAR: f32 = 1.0e-6;

/// The score of a page as a hit states it: with Python's `round`, from the exact value and half to even.
pub fn rounded(score: f32) -> f64 {
    format!("{score:.4}").parse().unwrap_or(0.0)
}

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
    /// The page whose row a Source shows, when it has none of its own.
    lenders: HashMap<String, String>,
    /// The pages that can have brought a Source to its place, where not only the Source itself can.
    brought: HashMap<String, Vec<String>>,
    /// The pages whose best row is known only by its rounded score.
    rough: HashSet<String>,
    /// The place of each page in `ranking`, read once the lane is whole: a filter can make it thousands long.
    held: OnceCell<HashMap<String, usize>>,
}

impl Lane {
    /// The lane over the best `most` of `rows`, with at most `depth` pages. The rows are sorted best first, then by
    /// path.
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

    /// The same lane when only the rows in `front` have the scores of their stored bytes. Those in `back`, which come
    /// after them, have rounded ones, each off by `ROUNDING` at most.
    pub fn rough(front: &[Row], back: &[Row], most: usize) -> Lane {
        // A row of `front` keeps its place when no row of `back` can score as much.
        let reach = back[0].score + ROUNDING + NEAR;
        let apart = |at: &usize| {
            let last = front[*at - 1].score;
            last > reach && front.get(*at).is_none_or(|next| last - next.score > NEAR)
        };
        let first = (1..=front.len()).rev().find(apart).unwrap_or(0);
        let mut lane = Lane::new(&front[..first], most, usize::MAX);
        let ahead = lane.ranking.len();

        let mut rest: Vec<&Row> = front[first..].iter().chain(back).collect();
        rest.sort_by(|one, other| other.score.total_cmp(&one.score));
        // Two rows this close can stand in either order.
        let blur = 2.0 * ROUNDING + NEAR;
        let room = most - first;
        let last = if rest.len() > room { rest[room - 1].score } else { f32::NEG_INFINITY };
        rest.retain(|row| {
            let fresh = row.score >= last - blur && !lane.best.contains_key(&*row.path);
            fresh && lane.best.insert(row.path.to_string(), (row.chunk, row.score)).is_none()
        });
        for row in &rest {
            let places = (
                ahead + rest.partition_point(|other| other.score > row.score + blur),
                ahead + rest.partition_point(|other| other.score >= row.score - blur) - 1,
            );
            lane.spans.insert(row.path.to_string(), places);
            if row.score <= last + blur {
                lane.edge.insert(row.path.to_string());
            }
            lane.rough.insert(row.path.to_string());
            lane.ranking.push(row.path.to_string());
        }
        lane
    }

    /// Whether the row that `path` shows is not known here.
    pub fn guesses(&self, path: &str) -> bool {
        self.rough.contains(path)
    }

    /// Whether some page could hold another place.
    pub fn open(&self) -> bool {
        !self.spans.is_empty() || !self.edge.is_empty()
    }

    /// The lane with each part and frame of a Source as that Source.
    pub fn collapse(&self, parents: &mut Parents) -> Result<Lane, Reason> {
        let (best, alike, rough) = (self.best.clone(), self.alike.clone(), self.rough.clone());
        let mut lane = Lane { best, alike, rough, ..Lane::default() };
        let known: HashSet<String> = parents.joined.keys().cloned().collect();
        // The first page of each Source, and the Sources for which another one can come first.
        let mut firsts: HashMap<String, String> = HashMap::new();
        let mut doubted: Vec<String> = Vec::new();
        let either = |one: &str, behind: &str| match (self.spans.get(one), self.spans.get(behind)) {
            (Some((_, last)), Some((first, _))) => first <= last,
            _ => false,
        };
        let mut members: HashMap<String, Vec<String>> = HashMap::new();
        let standing = parents.standings(&self.ranking, |page, parent| {
            members.entry(parent.to_owned()).or_default().push(page.to_owned());
            let first = firsts.entry(parent.to_owned()).or_insert_with(|| page.to_owned());
            let sure = if first == page { !self.edge.contains(page) } else { !either(first, page) };
            if !sure || self.edge.contains(parent) {
                doubted.push(parent.to_owned());
            }
            if parents::give(&mut lane.best, page, parent) {
                lane.lenders.insert(parent.to_owned(), page.to_owned());
                parents::give(&mut lane.alike, page, parent);
                if lane.rough.remove(page) {
                    lane.rough.insert(parent.to_owned());
                }
            }
        })?;
        // Pages that shared their places still do, among those that are left.
        let left = |end: usize| standing.partition_point(|(at, _)| *at < end);
        for (at, path) in &standing {
            let page = &self.ranking[*at];
            if self.edge.contains(page) {
                lane.edge.insert(path.clone());
            }
            if let Some(mut members) = members.remove(path) {
                members.push(path.clone());
                members.retain(|member| member == page || (self.place(member).is_some() && either(page, member)));
                lane.brought.insert(path.clone(), members);
            }
            let places = self.spans.get(page).map(|(first, last)| (left(*first), left(last + 1) - 1));
            if let Some(places) = places.filter(|(first, last)| first < last) {
                lane.spans.insert(path.clone(), places);
            }
            lane.ranking.push(path.clone());
        }
        let edge: Vec<String> = self.edge.iter().cloned().collect();
        let standing = parents.standings(&edge, |_, parent| {
            if !firsts.contains_key(parent) {
                doubted.push(parent.to_owned());
            }
        })?;
        for (_, path) in standing {
            if lane.place(&path).is_none() {
                lane.edge.insert(path);
            }
        }
        for parent in doubted.iter().filter(|parent| !known.contains(*parent)) {
            if let Some(joined) = parents.joined.get_mut(parent) {
                joined.sure = false;
            }
        }
        Ok(lane)
    }

    /// The best and the worst place that `path` can hold. No worst place when it can also be missing.
    fn places(&self, path: &str) -> (Option<usize>, Option<usize>) {
        let span = self.spans.get(path).copied();
        if self.edge.contains(path) {
            return (Some(span.map_or_else(|| self.sure(), |(first, _)| first)), None);
        }
        span.map_or_else(|| (self.place(path), self.place(path)), |(first, last)| (Some(first), Some(last)))
    }

    fn place(&self, path: &str) -> Option<usize> {
        self.held.get_or_init(|| self.ranking.iter().cloned().zip(0..).collect()).get(path).copied()
    }

    /// How many pages the lane holds in every order.
    fn sure(&self) -> usize {
        self.ranking.iter().take_while(|path| !self.edge.contains(*path)).count()
    }

    /// Whether `path` can be missing from the lane.
    pub fn unsure(&self, path: &str) -> bool {
        self.edge.contains(path)
    }

    /// Whether a reply can state the place of `path` and its score: neither changes in another order
    /// of the lane or with the rounding of another machine.
    pub fn states(&self, path: &str) -> bool {
        let same = |(_, score): &(i64, f32)| rounded(score - NEAR) == rounded(score + NEAR);
        !self.edge.contains(path) && !self.spans.contains_key(path) && self.best.get(path).is_none_or(same)
    }

    /// The pages that can be missing from the lane, held or not.
    pub fn edge(&self) -> impl Iterator<Item = &String> {
        self.edge.iter()
    }

    /// The pages that can lead the lane.
    pub fn leads(&self) -> impl Iterator<Item = &String> {
        let absent = self.edge.iter().filter(|path| self.place(path).is_none());
        self.ranking.iter().chain(absent).filter(|path| self.places(path).0 == Some(0))
    }

    /// The groups of places that the lane's first `count` pages share, or None when one of these pages can be missing.
    /// The last group reaches past `count` when the cut falls inside it.
    pub fn shared(&self, count: usize) -> Option<Vec<std::ops::Range<usize>>> {
        let mut groups = Vec::new();
        for (at, path) in self.ranking.iter().take(count).enumerate() {
            match self.places(path) {
                (_, None) => return None,
                _ if self.guesses(path) => return None,
                (Some(first), Some(last)) if first == at && last > first => groups.push(first..last + 1),
                _ => {}
            }
        }
        Some(groups)
    }

    /// The page that holds the rows of `path`: itself, or a page of its own that ranked for it.
    pub fn holder<'p>(&'p self, path: &'p str) -> &'p str {
        self.lenders.get(path).map_or(path, String::as_str)
    }

    /// The pages that can have brought `path` to its place: itself, or pages of its own.
    pub fn bringers<'p>(&'p self, path: &'p String) -> impl Iterator<Item = &'p String> {
        self.brought.get(path).map_or(std::slice::from_ref(path), Vec::as_slice).iter()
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
    /// Places in the first lane that words lend: a page that the lane holds too takes the better one.
    pub stand_ins: &'a rank::StandIns,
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
        let mut stand_in = self.stand_ins.get(path).copied();
        for (lane, weight) in self.lanes.iter().zip(self.weights) {
            let (mut best, mut worst) = lane.places(path);
            if let Some(lent) = stand_in.take() {
                let better = |own: Option<usize>| Some(own.map_or(lent, |own| own.min(lent)));
                (best, worst) = (better(best), better(worst));
            }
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
    use crate::resident::matrix::decisive;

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
        assert_eq!((whole.shared(1), whole.shared(2), whole.shared(9)), (Some(vec![0..2]), Some(vec![0..2]), Some(vec![0..2, 2..4])));
        for cut in [Lane::new(&rows, 4, 9), Lane::new(&rows, 9, 3)] {
            assert_eq!(places(&cut), [first[0], first[1], ("c", Some(2), None), ("d", Some(2), None)]);
            assert_eq!(cut.ranking, ["a", "b", "c"]);
            assert_eq!(cut.shared(3), None);
        }
        // A second row of a page that the lane holds changes nothing.
        assert!(!Lane::new(&[row("a", 0, 0.9), row("a", 1, 0.5), row("b", 0, 0.5)], 9, 9).open());
        assert!(!Lane::new(&rows[..3], 9, 9).unsure("a"));
    }

    fn numbers() -> impl FnMut(u64) -> u64 {
        let mut state = 0x9e37_79b9_7f4a_7c15_u64;
        move |most| {
            state ^= state << 13;
            state ^= state >> 7;
            state ^= state << 17;
            state % most
        }
    }

    fn sorted(mut rows: Vec<Row>) -> Vec<Row> {
        rows.sort_by(|one, other| other.score.total_cmp(&one.score).then((&one.path, one.chunk).cmp(&(&other.path, other.chunk))));
        rows
    }

    /// A wide filter reads only the rows that can decide a place. One left out too many, or not counted at the cut,
    /// would move every page behind it.
    #[test]
    fn a_lane_is_the_same_without_the_rows_that_decide_nothing() {
        let mut next = numbers();
        let mut left = 0;
        for most in [1, 7, 60, 150, 299, 300, 900] {
            let exact: Vec<Row> = (0..300)
                .map(|chunk| row(&format!("page {}", next(40)), chunk, 0.5 + next(10_000) as f32 * 2.0e-6))
                .collect();
            let blur = |score: f32, by: u64| score + ROUNDING * 0.99 * (by as f32 / 500.0 - 1.0);
            let coarse = exact.iter().map(|held| Row { score: blur(held.score, next(1001)), ..held.clone() }).collect();
            let near = sorted(coarse);
            let cut = near.get(most - 1).map_or(0.0, |last| last.score - 2.0 * ROUNDING);
            let near: Vec<Row> = near.into_iter().filter(|held| held.score >= cut).collect();
            let read = |rows: Vec<Row>| sorted(rows.iter().map(|held| exact[held.chunk as usize].clone()).collect());
            let (few, taken) = decisive(near.clone(), most);
            left += near.len() - few.len();
            for depth in [5, 40] {
                let (whole, lane) = (Lane::new(&read(near.clone()), most, depth), Lane::new(&read(few.clone()), taken, depth));
                assert_eq!((places(&lane), &lane.ranking, &lane.best), (places(&whole), &whole.ranking, &whole.best));
                assert_eq!(lane.alike, whole.alike);
            }
        }
        assert!(left > 300, "{left}");
    }

    /// A lane that knows only its first rows says of each page which places it can hold. One that says too little gives
    /// a hit the place, the row or the neighbour that a rounded score suggests.
    #[test]
    fn a_lane_with_rounded_scores_allows_the_places_of_the_stored_ones() {
        let mut next = numbers();
        let (mut sure, mut open, mut missing) = (0, 0, 0);
        for (read, most) in [(0, 300), (1, 300), (40, 60), (40, 150), (120, 299), (299, 300)] {
            let exact: Vec<Row> = (0..300)
                .map(|chunk| row(&format!("page {}", next(90)), chunk, 0.5 + next(10_000) as f32 * 4.0e-6))
                .collect();
            let blur = |score: f32, by: u64| score + ROUNDING * 0.99 * (by as f32 / 500.0 - 1.0);
            let near = sorted(exact.iter().map(|held| Row { score: blur(held.score, next(1001)), ..held.clone() }).collect());
            let stored = |rows: &[Row]| sorted(rows.iter().map(|held| exact[held.chunk as usize].clone()).collect());
            let whole = Lane::new(&stored(&near), most, usize::MAX);
            let lane = Lane::rough(&stored(&near[..read]), &near[read..], most);
            for path in whole.ranking.iter().chain(&lane.ranking) {
                let ((best, worst), at) = (lane.places(path), whole.places(path));
                match at {
                    (Some(first), Some(last)) => {
                        assert!(best.is_some_and(|best| best <= first), "{path}");
                        assert!(worst.is_none_or(|worst| worst >= last), "{path}");
                    }
                    // Not all of the pages that share the end fit, or this one is behind it.
                    (at, _) => assert!(worst.is_none() && at.is_none_or(|at| best <= Some(at)), "{path}"),
                }
                if !lane.guesses(path) {
                    assert_eq!((at, whole.rows(path), &whole.best[path]), ((best, worst), lane.rows(path), &lane.best[path]));
                    sure += 1;
                }
                open += usize::from(best < worst);
                missing += usize::from(worst.is_none());
            }
        }
        assert!(sure > 40 && open > 200 && missing > 10, "{sure} {open} {missing}");
    }

    /// The best chunk decides which text a hit shows, so two chunks of a page that score alike are both named.
    #[test]
    fn a_page_with_two_best_chunks_names_both() {
        let lane = Lane::new(&[row("a", 3, 0.5), row("a", 7, 0.5), row("a", 9, 0.4)], 9, 9);
        assert_eq!((lane.open(), lane.rows("a")), (false, vec![3, 7]));
    }

    /// A detailed hit states the place and the score of its page. One that depends on the order of two rows, or on how
    /// a machine rounds, can differ from the worker's.
    #[test]
    fn a_place_or_a_score_that_can_differ_is_not_stated() {
        let lane = Lane::new(&[row("a", 0, 0.9), row("b", 0, 0.8), row("c", 0, 0.8), row("d", 0, 0.12345)], 9, 9);
        assert_eq!(["a", "b", "d", "absent"].map(|path| lane.states(path)), [true, false, false, true]);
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
            stand_ins: &[("waits".to_owned(), 0), ("a".to_owned(), 5), ("c".to_owned(), 1)].into(),
            weights: &[1.0; rank::LANES.len()],
            config: &config,
        };
        let wins = |one, other| beats((one, contest.bounds(one)), (other, contest.bounds(other)));
        assert!(wins("a", "b") && wins("a", "c") && wins("c", "b") && !wins("b", "c"));
        let bounds = contest.bounds("a");
        assert_eq!((bounds.low, bounds.high), (1.0 / 62.0 + 1.0 / 61.0, 1.0 / 61.0 + 1.0 / 61.0));
        // A page that the lane holds by its opening takes the better place, and a worse one takes nothing from it.
        let bounds = contest.bounds("c");
        assert_eq!((bounds.low, bounds.high), (1.0 / 62.0 + 1.0 / 62.0, 1.0 / 62.0 + 1.0 / 62.0));
        // A place taken from the words is known, whatever the order of the lane.
        let bounds = contest.bounds("waits");
        assert_eq!((bounds.low, bounds.high), (1.0 / 61.0, 1.0 / 61.0));
    }
}
