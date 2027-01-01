//! Which part of the agenda a dated row belongs to, and what one collection adds to it.
//!
//! The rules are the `CASE` expressions of `agenda.py` (`_DATED_BRANCHES`, `_FOLLOW`, `_RECORDS_PART`). SQL reads a
//! comparison with a missing date as NULL, which no branch takes, so a plain false says the same.

use std::cmp::Ordering;
use std::collections::BTreeSet;

use blake2::digest::consts::U8;
use blake2::{Blake2b, Digest};
use serde::Deserialize;

use super::day::{Bound, Today, When};

pub const TODAY: usize = 0;
pub const WAITING: usize = 1;
pub const OVERDUE: usize = 2;
pub const NEXT_DAYS: usize = 3;
pub const ENDED: usize = 4;
pub const AGREED: usize = 5;
/// The parts in the order in which a row meets them. They are the block's own keys.
pub const PARTS: [&str; 6] = ["today", "waiting", "overdue", "next_days", "ended_open", "agreed_undated"];

/// A row of `item_dates`.
#[derive(Clone, Debug, PartialEq)]
pub struct Dated {
    pub row: i64,
    pub status: Option<String>,
    pub starts: Option<When>,
    pub finishes: Option<When>,
    pub due: Option<When>,
    pub commitment: Option<String>,
    pub owner: Option<String>,
    pub deferred: Option<When>,
    /// Whether the row ends (`agenda._ENDING`): its end is the day to act by, and its due day the last day. The tally of
    /// its plan says so.
    pub ending: bool,
}

impl Dated {
    /// The date that a part is ordered by.
    fn first(&self) -> Option<&str> {
        let act_by = self.finishes.as_ref().filter(|_| self.ending);
        let days = [self.starts.as_ref(), act_by, self.due.as_ref(), self.finishes.as_ref()];
        days.into_iter().flatten().next().map(|when| when.text.as_str())
    }

    /// `agenda._ENDING` in a plan that reads the end and the due day from two fields.
    fn ends(&self, day: &Today) -> bool {
        match (&self.starts, &self.finishes, &self.due) {
            (None, Some(finishes), Some(due)) => {
                day.away(due).zip(day.away(finishes)).is_some_and(|(due, finishes)| due >= finishes)
            }
            _ => false,
        }
    }

    /// `agenda.row_order` within a part. A row without a date comes first.
    pub fn order(&self, other: &Dated) -> Ordering {
        (self.first(), self.row).cmp(&(other.first(), other.row))
    }

    fn on_today(&self, day: &Today) -> bool {
        let covers = self.starts.as_ref().is_some_and(|starts| day.before(starts, Bound::Tomorrow))
            && self.finishes.as_ref().is_some_and(|finishes| !day.before(finishes, Bound::Today));
        // A start with no end is on its start day only.
        covers
            || self.finishes.is_none() && day.within(self.starts.as_ref(), Bound::Today, Bound::Tomorrow)
            || day.within(self.due.as_ref(), Bound::Today, Bound::Tomorrow)
    }

    fn soon(&self, day: &Today) -> bool {
        [&self.starts, &self.due].into_iter().any(|when| day.within(when.as_ref(), Bound::Tomorrow, Bound::Beyond))
    }

    /// The part of a Records row, which only a day ahead can give it.
    fn upcoming(&self, day: &Today) -> Option<usize> {
        if self.on_today(day) {
            Some(TODAY)
        } else {
            self.soon(day).then_some(NEXT_DAYS)
        }
    }

    /// The dated part of a plan's row.
    fn dated(&self, day: &Today, awaits: &[String]) -> Option<usize> {
        let past = |when: &Option<When>| when.as_ref().is_some_and(|when| day.before(when, Bound::Today));
        // An end with no start is a deadline.
        let deadline = self.finishes.as_ref().filter(|_| self.starts.is_none());
        if self.on_today(day) || day.within(deadline, Bound::Today, Bound::Tomorrow) {
            Some(TODAY)
        } else if self.status.as_ref().is_some_and(|status| awaits.contains(status)) {
            Some(WAITING)
        } else if past(&self.due) || deadline.is_some_and(|finishes| day.before(finishes, Bound::Today)) {
            Some(OVERDUE)
        } else if self.soon(day) || day.within(deadline, Bound::Tomorrow, Bound::Beyond) {
            Some(NEXT_DAYS)
        } else {
            (self.starts.is_some() && past(&self.finishes)).then_some(ENDED)
        }
    }

    /// Whether the row's deferral names a later day.
    fn put_off(&self, day: &Today) -> bool {
        self.deferred.as_ref().is_some_and(|until| !day.before(until, Bound::Tomorrow))
    }

    /// How near the row's end or due day is, when that day gives the row a mark (`agenda._NEAREST`).
    fn nearest(&self, day: &Today) -> Option<i64> {
        if self.put_off(day) {
            return None;
        }
        let days = [&self.finishes, &self.due].into_iter().flatten();
        days.filter(|when| day.before(when, Bound::Beyond)).filter_map(|when| day.near(when)).min()
    }

    /// The row's place among those that a mark can go to: for the two nearest, and for the draw of the rest.
    fn rank(&self, near: i64, day: &Today) -> (Nearest, i64) {
        let away = |when: &Option<When>| when.as_ref().filter(|_| self.ending).and_then(|when| day.away(when));
        let (act_by, last) = (away(&self.finishes), away(&self.due));
        // A row that ends counts as such among the nearest until its last day has passed.
        let ahead = last.is_some_and(|last| last >= 0);
        let week = day.week;
        let group = if [act_by, last].into_iter().flatten().any(|days| (0..=week).contains(&days)) {
            0
        } else if ahead && act_by.is_some_and(|days| (-week..0).contains(&days)) {
            1
        } else {
            2 + near % 2
        };
        ((near / 2, !ahead, near % 2), group)
    }

    /// What a row without a dated part is to the owner.
    fn follow(&self, day: &Today, values: &Values, follow_up: Option<&FollowUp>) -> Option<Follow> {
        let commitment = self.commitment.as_ref()?;
        let ahead = |when: &Option<When>| when.as_ref().is_some_and(|when| !day.before(when, Bound::Today));
        if ahead(&self.starts) || ahead(&self.finishes) || ahead(&self.due) {
            return None;
        }
        // Another person's row comes before an unknown commitment, so an old value on their row names no gap.
        let whose = follow_up.map_or(Whose::Unsaid, |follow_up| follow_up.whose(self.owner.as_ref()));
        if whose == Whose::Another {
            return None;
        }
        if !values.commitments.contains(commitment) {
            return Some(Follow::Unknown);
        }
        if !values.agreed.contains(commitment) {
            return None;
        }
        if whose == Whose::Unsaid {
            return Some(Follow::Undeclared);
        }
        Some(if self.put_off(day) { Follow::PutOff } else { Follow::Listed })
    }
}

/// What a row with no date from today on is to the owner.
#[derive(Clone, Copy, PartialEq)]
enum Follow {
    Listed,
    PutOff,
    /// Its plan does not say whether it is the owner's.
    Undeclared,
    /// Its commitment is a value that the registry does not hold.
    Unknown,
}

#[derive(Clone, Copy, PartialEq)]
enum Whose {
    Owner,
    Another,
    Unsaid,
}

/// A plan's `follow_up` declaration.
#[derive(Clone, Debug, Default, PartialEq, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct FollowUp {
    pub owner: Option<String>,
    pub deferred_until: Option<String>,
    pub deferral_note: Option<String>,
    /// The owner values that mean the vault's owner. None when the plan does not say.
    pub vault_owner: Option<Vec<String>>,
    /// Whether a row with no owner value is the vault owner's.
    pub vault_owner_default: bool,
}

impl FollowUp {
    fn whose(&self, owner: Option<&String>) -> Whose {
        let named = self.vault_owner.as_deref();
        match owner {
            _ if named == Some(&[]) => Whose::Another,
            None if self.vault_owner_default => Whose::Owner,
            None => Whose::Unsaid,
            Some(owner) => match named {
                Some(named) if named.contains(owner) => Whose::Owner,
                Some(_) => Whose::Another,
                None => Whose::Unsaid,
            },
        }
    }

    /// Whether the plan says anything of whose its rows are.
    pub fn answers(&self) -> bool {
        self.vault_owner.is_some() || self.vault_owner_default
    }
}

/// The Planning values that the rules read, as the registry holds them for this vault.
#[derive(Clone, Debug, PartialEq, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Values {
    /// The statuses whose class is open, those of any class that wait on someone, and every status.
    pub open: Vec<String>,
    pub awaits: Vec<String>,
    pub statuses: Vec<String>,
    /// The commitments that are agreed, and every commitment.
    pub agreed: Vec<String>,
    pub commitments: Vec<String>,
}

/// How many rows the agenda keeps of its live parts, of the ended ones and of the draw, and how many it marks: the
/// nearest to today, then those that the day draws of the rest.
#[derive(Clone, Copy, Debug, PartialEq, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Kept {
    pub rows: usize,
    pub ended: usize,
    pub agreed: usize,
    pub raised_nearest: usize,
    pub raised_drawn: usize,
}

/// A row that the agenda may serve, with its part.
#[derive(Clone, Debug, PartialEq)]
pub struct Placed {
    pub part: usize,
    pub row: Dated,
}

impl Placed {
    fn order(&self, other: &Placed) -> Ordering {
        self.part.cmp(&other.part).then_with(|| self.row.order(&other.row))
    }
}

/// `agenda._draw`: a row's place in the day's draw.
fn draw(day: &str, row: i64) -> [u8; 8] {
    Blake2b::<U8>::digest(format!("{day}:{row}")).into()
}

/// How near a row's day is (`agenda._BY_NEAREST`): the days between, then whether it is no row that still ends, then
/// whether the day is past.
type Nearest = (i64, bool, i64);

/// A live row of a plan that may get a mark: how near its end or due day is, whom the draw asks first
/// (`agenda._DRAW_GROUP`), and its place in the day's draw.
#[derive(Clone, Debug, PartialEq)]
struct Candidate {
    near: Nearest,
    group: i64,
    draw: [u8; 8],
    placed: Placed,
}

/// Keep the rows that get a mark: the nearest ones, then those that the day draws of the rest, group by group. A row
/// that gets one out of all plans gets one out of its own plan, so this trims one plan's rows and then those of all.
fn mark<T>(rows: &mut Vec<T>, kept: Kept, candidate: impl Fn(&T) -> &Candidate) {
    let row = |one: &Candidate| one.placed.row.row;
    rows.sort_unstable_by_key(|one| (candidate(one).near, row(candidate(one))));
    let mut rest = rows.split_off(kept.raised_nearest.min(rows.len()));
    rest.sort_unstable_by_key(|one| (candidate(one).group, candidate(one).draw, row(candidate(one))));
    rest.truncate(kept.raised_drawn);
    rows.append(&mut rest);
}

/// What one collection's rows add to the agenda of one day. The counts are exact; the rows are those that the whole
/// agenda could keep, because a row that is not among the first of its own collection is not among the first of all.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Tally {
    pub counts: [i64; PARTS.len()],
    /// The rows of a Records collection that its own states close.
    pub closed: i64,
    pub put_off: i64,
    pub undeclared: i64,
    pub unknown: i64,
    /// The statuses that the registry does not know.
    pub strange: Vec<String>,
    pub live: Vec<Placed>,
    pub ended: Vec<Placed>,
    agreed: Vec<([u8; 8], Placed)>,
    /// The live rows of a plan that a mark can go to.
    raised: Vec<Candidate>,
}

impl Tally {
    /// The open rows of one plan. `paired` says that it reads the end and the due day from two fields.
    pub fn plan(
        rows: impl IntoIterator<Item = Dated>,
        day: &Today,
        values: &Values,
        follow_up: Option<&FollowUp>,
        paired: bool,
        kept: Kept,
    ) -> Tally {
        let mut tally = Tally::default();
        for mut row in rows {
            row.ending = paired && row.ends(day);
            let part = match row.dated(day, &values.awaits) {
                Some(part) => part,
                None => match row.follow(day, values, follow_up) {
                    Some(Follow::Listed) => AGREED,
                    Some(Follow::PutOff) => {
                        tally.put_off += 1;
                        continue;
                    }
                    Some(Follow::Undeclared) => {
                        tally.undeclared += 1;
                        continue;
                    }
                    Some(Follow::Unknown) => {
                        tally.unknown += 1;
                        continue;
                    }
                    None => continue,
                },
            };
            if let Some(near) = row.nearest(day).filter(|_| part < ENDED) {
                let (near, group) = row.rank(near, day);
                let placed = Placed { part, row: row.clone() };
                tally.raised.push(Candidate { near, group, draw: draw(&day.iso, row.row), placed });
            }
            tally.keep(Placed { part, row }, day);
            tally.trim(kept, false);
        }
        tally.trim(kept, true);
        tally
    }

    /// The rows of one Records collection that a seek by date found.
    pub fn records(rows: impl IntoIterator<Item = Dated>, day: &Today, closed: &[String], kept: Kept) -> Tally {
        let mut tally = Tally::default();
        for row in rows {
            let Some(part) = row.upcoming(day) else {
                continue;
            };
            if row.status.as_ref().is_some_and(|status| closed.contains(status)) {
                tally.closed += 1;
                continue;
            }
            tally.keep(Placed { part, row }, day);
            tally.trim(kept, false);
        }
        tally.trim(kept, true);
        tally
    }

    fn keep(&mut self, placed: Placed, day: &Today) {
        self.counts[placed.part] += 1;
        match placed.part {
            AGREED => self.agreed.push((draw(&day.iso, placed.row.row), placed)),
            ENDED => self.ended.push(placed),
            _ => self.live.push(placed),
        }
    }

    /// Drop the rows that the agenda cannot keep. Before the last time, only a list that has grown is sorted.
    fn trim(&mut self, kept: Kept, last: bool) {
        const GROWN: usize = 256;
        let due = |length: usize| last || length >= GROWN;
        if due(self.live.len()) {
            self.live.sort_unstable_by(Placed::order);
            self.live.truncate(kept.rows);
        }
        if due(self.ended.len()) {
            self.ended.sort_unstable_by(Placed::order);
            self.ended.truncate(kept.ended);
        }
        if due(self.agreed.len()) {
            self.agreed.sort_unstable_by(|left, right| (left.0, left.1.row.row).cmp(&(right.0, right.1.row.row)));
            self.agreed.truncate(kept.agreed);
        }
        if due(self.raised.len()) {
            mark(&mut self.raised, kept, |one| one);
        }
    }
}

/// The rows that the agenda of all collections keeps, each with the collection that holds it: the live ones, the
/// ended ones and the drawn ones, each in the order in which the block serves it.
pub struct Chosen<'a> {
    /// The live rows that the agent names unasked.
    pub raised: BTreeSet<i64>,
    pub live: Vec<(&'a str, &'a Placed)>,
    pub ended: Vec<(&'a str, &'a Placed)>,
    pub agreed: Vec<(&'a str, &'a Placed)>,
}

/// The rows left when a limit cuts them from the end: those without a mark, those with one, those that end
/// (`agenda._keep`). `marked` says whether a row has a mark, and whether it ends.
pub fn keep<T>(rows: &mut Vec<T>, limit: usize, marked: impl Fn(&T) -> (bool, bool)) {
    while rows.len() > limit {
        let weight = |at: &usize| match marked(&rows[*at]) {
            (false, _) => 0,
            (true, ending) => 1 + i32::from(ending),
        };
        let Some(last) = (0..rows.len()).rev().min_by_key(weight) else { return };
        rows.remove(last);
    }
}

pub fn choose<'a>(tallies: impl Iterator<Item = (&'a str, &'a Tally)> + Clone, kept: Kept) -> Chosen<'a> {
    let first = |rows: fn(&Tally) -> &Vec<Placed>, limit: usize| {
        let mut all: Vec<(&str, &Placed)> = Vec::new();
        for (collection, tally) in tallies.clone() {
            all.extend(rows(tally).iter().map(|placed| (collection, placed)));
        }
        all.sort_unstable_by(|left, right| left.1.order(right.1));
        all.truncate(limit);
        all
    };
    // Out of every row of every plan: a row near its day may stand far down its part.
    let mut marked: Vec<(&str, &Candidate)> = Vec::new();
    for (collection, tally) in tallies.clone() {
        marked.extend(tally.raised.iter().map(|one| (collection, one)));
    }
    mark(&mut marked, kept, |one| one.1);
    let raised: BTreeSet<i64> = marked.iter().map(|(_, one)| one.placed.row.row).collect();
    let mut live = first(|tally| &tally.live, kept.rows);
    let known: BTreeSet<i64> = live.iter().map(|(_, placed)| placed.row.row).collect();
    live.extend(marked.into_iter().map(|(id, one)| (id, &one.placed)).filter(|(_, one)| !known.contains(&one.row.row)));
    live.sort_unstable_by(|left, right| left.1.order(right.1));
    keep(&mut live, kept.rows, |(_, placed)| (raised.contains(&placed.row.row), placed.row.ending));
    let mut drawn: Vec<(&[u8; 8], &str, &Placed)> = Vec::new();
    for (collection, tally) in tallies.clone() {
        drawn.extend(tally.agreed.iter().map(|(place, placed)| (place, collection, placed)));
    }
    drawn.sort_unstable_by(|left, right| (left.0, left.2.row.row).cmp(&(right.0, right.2.row.row)));
    drawn.truncate(kept.agreed);
    Chosen {
        raised,
        live,
        ended: first(|tally| &tally.ended, kept.ended),
        agreed: drawn.into_iter().map(|(_, collection, placed)| (collection, placed)).collect(),
    }
}
