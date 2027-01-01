//! The level of likeness that chance alone reaches (`chance_band`): the median of all scores, and so many times
//! their spread above it that the best of as many unrelated rows would seldom pass.

use std::cell::RefCell;
use std::collections::HashMap;

use serde::Deserialize;

use crate::protocol::Reason;
use crate::search::ties::NEAR;

/// `chance_band._BAND_MIN_SPREAD`.
const LEAST_SPREAD: f64 = 1e-6;
/// The spread of a normal distribution, in its median deviations.
const DEVIATIONS: f64 = 1.4826;

/// `read_engine_recall_state._band`.
#[derive(Clone, Copy, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    alpha: f64,
    /// Fewer rows than this say nothing about chance.
    pub least_rows: usize,
    /// More anchors than this near one turn say nothing about any of them.
    pub most_anchors: usize,
    /// How many tokens of a turn its vector reads.
    pub turn_tokens: usize,
}

/// Scores that may each be off by `loose`, and how to read one exactly.
pub struct Scores<'s> {
    pub rough: &'s [f32],
    pub loose: f64,
    pub exact: &'s mut dyn FnMut(usize) -> Result<f32, Reason>,
}

/// `chance_band.chance_level`: the middle and the spread of scores of which a query is about few.
pub struct Chance {
    centre: f64,
    spread: f64,
    alpha: f64,
}

impl Chance {
    /// None for scores that say nothing about chance.
    pub fn of(scores: &[f32], alpha: f64, least: usize) -> Option<Chance> {
        if !(alpha > 0.0 && alpha < 1.0) || scores.len() < least.max(1) {
            return None;
        }
        let median = |values: &[f64]| { let (lower, upper) = middle(values); (lower + upper) / 2.0 };
        let mut values: Vec<f64> = scores.iter().map(|score| f64::from(*score)).collect();
        let centre = median(&values);
        values.iter_mut().for_each(|value| *value = (*value - centre).abs());
        let spread = DEVIATIONS * median(&values);
        (spread >= LEAST_SPREAD).then_some(Chance { centre, spread, alpha })
    }

    /// The score that the best of `choices` rows passes by chance in `alpha` of all cases, and how far it moves at
    /// most when every score moves by one.
    pub fn floor(&self, choices: usize) -> (f64, f64) {
        let level = normal((1.0 - self.alpha).powf(1.0 / choices as f64));
        (self.centre + level * self.spread, slope(level))
    }
}

struct Level {
    threshold: f64,
    spread: f64,
    /// How far the threshold moves when every score moves by one.
    slope: f64,
}

impl Rules {
    /// The rows that clear the level of their own population, with their exact scores; None for a population that
    /// says nothing about chance. A row that rounding could put on either side refuses.
    pub fn cleared(&self, scores: &mut Scores) -> Result<Option<Vec<(usize, f32)>>, Reason> {
        self.over(scores, None)
    }

    /// The rows, of all, that clear the level of these alone (`chance_band.semantic_threshold`).
    pub fn cleared_over(&self, scores: &mut Scores, some: &[usize]) -> Result<Option<Vec<(usize, f32)>>, Reason> {
        self.over(scores, Some(some))
    }

    /// Whether `best` could pass for more than chance as the best of `choices` rows (`chance_band.chance_floor`),
    /// where rounding may speak for it; None for a population that says nothing about chance.
    pub fn may_pass(&self, rough: &[f32], loose: f64, choices: usize, best: f32) -> Result<Option<bool>, Reason> {
        if rough.len() < self.least_rows.max(1) || choices == 0 {
            return Ok(None);
        }
        if rough.iter().any(|score| !score.is_finite()) {
            return Err(Reason::VectorLane);
        }
        let level = normal((1.0 - self.alpha).powf(1.0 / choices as f64));
        let slope = 1.0 + 2.0 * DEVIATIONS * level.abs();
        let rough: Vec<f64> = rough.iter().map(|score| f64::from(*score)).collect();
        let found = self.level(level, slope, &rough, 0.0, &mut |at| Ok(rough[at]))?;
        // Rows that are all alike could owe their spread to the rounding.
        let found = found.filter(|found| found.spread > 4.0 * loose).ok_or(Reason::VectorLane)?;
        let blur = (found.slope + 1.0) * (loose + f64::from(NEAR));
        Ok(Some(f64::from(best) >= found.threshold - blur))
    }

    /// The score that the best of `choices` rows passes only by chance (`chance_band.chance_level`), against which each of
    /// `held` stands as it does in Python; None for a population that says nothing about chance. Refuses when rounding
    /// could put one of `held` on either side.
    pub fn floor(&self, scores: &mut Scores, choices: usize, held: &[f32]) -> Result<Option<f64>, Reason> {
        if scores.rough.len() < self.least_rows.max(1) || choices == 0 {
            return Ok(None);
        }
        if scores.rough.iter().any(|score| !score.is_finite()) {
            return Err(Reason::VectorLane);
        }
        let level = normal((1.0 - self.alpha).powf(1.0 / choices as f64));
        let rough: Vec<f64> = scores.rough.iter().map(|score| f64::from(*score)).collect();
        let loose = scores.loose;
        let clear = |found: &Level, loose: f64| {
            let blur = (found.slope + 1.0) * (loose + f64::from(NEAR));
            held.iter().all(|score| (f64::from(*score) - found.threshold).abs() > blur)
        };
        let first = self.level(level, slope(level), &rough, 0.0, &mut |at| Ok(rough[at]))?;
        // Rows that are all alike could owe their spread to the rounding.
        if let Some(first) = first.filter(|first| first.spread > 4.0 * loose && clear(first, loose)) {
            return Ok(Some(first.threshold));
        }
        let mut exact = |at: usize| (scores.exact)(at).map(f64::from);
        match self.level(level, slope(level), &rough, loose, &mut exact)? {
            Some(found) if !clear(&found, 0.0) => Err(Reason::VectorLane),
            found => Ok(found.map(|found| found.threshold)),
        }
    }

    fn over(&self, scores: &mut Scores, some: Option<&[usize]>) -> Result<Option<Vec<(usize, f32)>>, Reason> {
        let count = some.map_or(scores.rough.len(), <[usize]>::len);
        if count < self.least_rows.max(1) {
            return Ok(None);
        }
        if scores.rough.iter().any(|score| !score.is_finite()) {
            return Err(Reason::VectorLane);
        }
        let level = normal((1.0 - self.alpha).powf(1.0 / count as f64));
        let slope = slope(level);
        let rough: Vec<f64> = scores.rough.iter().map(|score| f64::from(*score)).collect();
        let near = f64::from(NEAR);
        let mut known: HashMap<usize, f32> = HashMap::new();
        let mut held = |at: usize| -> Result<f64, Reason> {
            if let Some(score) = known.get(&at) {
                return Ok(f64::from(*score));
            }
            let score = (scores.exact)(at)?;
            known.insert(at, score);
            Ok(f64::from(score))
        };
        // What the level is measured on.
        let of = |at: usize| some.map_or(at, |some| some[at]);
        let measured: Vec<f64> = (0..count).map(|at| rough[of(at)]).collect();
        // The rough level decides, unless a row stands where its rounding matters.
        let first = self.level(level, slope, &measured, 0.0, &mut |at| Ok(measured[at]))?;
        let loose = scores.loose;
        let settled = match &first {
            Some(first) => {
                let blur = (first.slope + 1.0) * (loose + near);
                rough.iter().all(|score| (score - first.threshold).abs() > blur)
            }
            // The spread itself is at the edge of what counts as one.
            None => false,
        };
        let found = if settled { first } else { self.level(level, slope, &measured, loose, &mut |at| held(of(at)))? };
        let Some(found) = found else {
            return Ok(None);
        };
        let mut cleared = Vec::new();
        for (at, score) in rough.iter().enumerate() {
            if *score < found.threshold - (found.slope + 1.0) * (loose + near) {
                continue;
            }
            let score = held(at)?;
            if !settled && (score - found.threshold).abs() <= (found.slope + 1.0) * near {
                return Err(Reason::VectorLane);
            }
            if score >= found.threshold {
                cleared.push((at, score as f32));
            }
        }
        Ok(Some(cleared))
    }

    fn level(
        &self,
        level: f64,
        slope: f64,
        rough: &[f64],
        loose: f64,
        exact: &mut dyn FnMut(usize) -> Result<f64, Reason>,
    ) -> Result<Option<Level>, Reason> {
        let exact = RefCell::new(exact);
        let read = |at: usize| (exact.borrow_mut())(at);
        let centre = median(rough, loose, &read)?;
        let apart: Vec<f64> = rough.iter().map(|score| (score - centre).abs()).collect();
        let spread = DEVIATIONS * median(&apart, loose, &|at| Ok((read(at)? - centre).abs()))?;
        // Python and this engine must agree on which side of the edge the spread is.
        if (spread - LEAST_SPREAD).abs() <= 4.0 * f64::from(NEAR) {
            return Err(Reason::VectorLane);
        }
        Ok((spread >= LEAST_SPREAD).then(|| Level { threshold: centre + level * spread, spread, slope }))
    }
}

fn slope(level: f64) -> f64 {
    1.0 + 2.0 * DEVIATIONS * level.abs()
}

/// The two values in the middle, or one of them twice.
fn middle(values: &[f64]) -> (f64, f64) {
    let (low, high) = ((values.len() - 1) / 2, values.len() / 2);
    let mut order = values.to_vec();
    let (below, middle, _) = order.select_nth_unstable_by(high, f64::total_cmp);
    let upper = *middle;
    (if low == high { upper } else { below.iter().copied().fold(f64::NEG_INFINITY, f64::max) }, upper)
}

/// The median of values that are each within `loose` of `rough`: a row further than twice that from the rough
/// median keeps its side of it.
fn median(rough: &[f64], loose: f64, exact: &impl Fn(usize) -> Result<f64, Reason>) -> Result<f64, Reason> {
    let (low, high) = ((rough.len() - 1) / 2, rough.len() / 2);
    let (lower, upper) = middle(rough);
    if loose == 0.0 {
        return Ok((lower + upper) / 2.0);
    }
    let (from, to) = (lower - 2.0 * loose, upper + 2.0 * loose);
    let before = rough.iter().filter(|value| **value < from).count();
    let mut near = Vec::new();
    for (at, value) in rough.iter().enumerate() {
        if (from..=to).contains(value) {
            near.push(exact(at)?);
        }
    }
    near.sort_unstable_by(f64::total_cmp);
    Ok((near[low - before] + near[high - before]) / 2.0)
}

/// `statistics.NormalDist().inv_cdf`: Wichura's algorithm AS241, as Python computes it.
fn normal(p: f64) -> f64 {
    let q = p - 0.5;
    if q.abs() <= 0.425 {
        let r = 0.180625 - q * q;
        let num = (((((((2.50908_09287_30122_6727e+3 * r + 3.34305_75583_58812_8105e+4) * r
            + 6.72657_70927_00870_0853e+4) * r
            + 4.59219_53931_54987_1457e+4) * r
            + 1.37316_93765_50946_1125e+4) * r
            + 1.97159_09503_06551_4427e+3) * r
            + 1.33141_66789_17843_7745e+2) * r
            + 3.38713_28727_96366_6080e+0)
            * q;
        let den = ((((((5.22649_52788_52854_5610e+3 * r + 2.87290_85735_72194_2674e+4) * r
            + 3.93078_95800_09271_0610e+4) * r
            + 2.12137_94301_58659_5867e+4) * r
            + 5.39419_60214_24751_1077e+3) * r
            + 6.87187_00749_20579_0830e+2) * r
            + 4.23133_30701_60091_1252e+1) * r
            + 1.0;
        return num / den;
    }
    let r = (-(if q <= 0.0 { p } else { 1.0 - p }).ln()).sqrt();
    let x = if r <= 5.0 {
        let r = r - 1.6;
        let num = ((((((7.74545_01427_83414_07640e-4 * r + 2.27238_44989_26918_45833e-2) * r
            + 2.41780_72517_74506_11770e-1) * r
            + 1.27045_82524_52368_38258e+0) * r
            + 3.64784_83247_63204_60504e+0) * r
            + 5.76949_72214_60691_40550e+0) * r
            + 4.63033_78461_56545_29590e+0) * r
            + 1.42343_71107_49683_57734e+0;
        let den = ((((((1.05075_00716_44416_84324e-9 * r + 5.47593_80849_95344_94600e-4) * r
            + 1.51986_66563_61645_71966e-2) * r
            + 1.48103_97642_74800_74590e-1) * r
            + 6.89767_33498_51000_04550e-1) * r
            + 1.67638_48301_83803_84940e+0) * r
            + 2.05319_16266_37758_82187e+0) * r
            + 1.0;
        num / den
    } else {
        let r = r - 5.0;
        let num = ((((((2.01033_43992_92288_13265e-7 * r + 2.71155_55687_43487_57815e-5) * r
            + 1.24266_09473_88078_43860e-3) * r
            + 2.65321_89526_57612_30930e-2) * r
            + 2.96560_57182_85048_91230e-1) * r
            + 1.78482_65399_17291_33580e+0) * r
            + 5.46378_49111_64114_36990e+0) * r
            + 6.65790_46435_01103_77720e+0;
        let den = ((((((2.04426_31033_89939_78564e-15 * r + 1.42151_17583_16445_88870e-7) * r
            + 1.84631_83175_10054_68180e-5) * r
            + 7.86869_13114_56132_59100e-4) * r
            + 1.48753_61290_85061_48525e-2) * r
            + 1.36929_88092_27358_05310e-1) * r
            + 5.99832_20655_58879_37690e-1) * r
            + 1.0;
        num / den
    };
    if q < 0.0 { -x } else { x }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_level_of_chance_is_the_one_that_python_computes() {
        // statistics.NormalDist().inv_cdf at these points.
        for (p, expected) in [(0.5, 0.0), (0.975, 1.9599639845400536), (0.95_f64.powf(1.0 / 100.0), 3.2834075352738945), (0.999999, 4.753424308817089)] {
            assert!((normal(p) - expected).abs() < 1e-12, "{p}: {}", normal(p));
        }
    }

    /// A level a hair too high hides a picture or a recording that Python shows. The expected value is Python's own.
    #[test]
    fn a_population_sets_the_level_that_python_computes() {
        let scores: Vec<f32> = (0..60).map(|at| (at * 37 % 61) as f32 / 100.0).collect();
        let (level, _) = Chance::of(&scores, 0.01, 50).unwrap().floor(60);
        assert!((level - 1.1292176248004206).abs() < 1e-9, "{level}");
        assert!(Chance::of(&scores, 0.01, 61).is_none());
        assert!(Chance::of(&[0.25; 60], 0.01, 50).is_none());
        assert!(Chance::of(&scores, 0.0, 50).is_none());
    }

    #[test]
    fn scores_read_at_half_precision_clear_the_rows_that_exact_ones_do() {
        // A rough median would move the level across the rows near it.
        let exact: Vec<f32> = (0..4001).map(|at| ((at * 7919 % 4001) as f32 / 4001.0 - 0.5) * 0.2).collect();
        let mut exact = exact;
        exact[17] = 0.4;
        exact[23] = 0.31;
        let rough: Vec<f32> = exact.iter().enumerate().map(|(at, score)| score + if at % 3 == 0 { 9e-4 } else { -9e-4 }).collect();
        let rules = Rules { alpha: 0.05, least_rows: 10, most_anchors: 3, turn_tokens: 0 };
        let read = |rough: &[f32], loose: f64| {
            rules.cleared(&mut Scores { rough, loose, exact: &mut |at| Ok(exact[at]) }).unwrap().unwrap()
        };
        let cleared = read(&rough, 1e-3);
        assert_eq!(cleared, read(&exact, 0.0));
        assert_eq!(cleared.iter().map(|(at, _)| *at).collect::<Vec<_>>(), [17]);
        assert_eq!(rules.cleared(&mut Scores { rough: &rough[..9], loose: 1e-3, exact: &mut |_| Ok(0.0) }).unwrap(), None);
    }

    /// A line that stands at the level of chance would be served by one side and left out by the other.
    #[test]
    fn a_line_at_the_level_of_chance_is_not_decided() {
        let exact: Vec<f32> = (0..4001).map(|at| ((at * 7919 % 4001) as f32 / 4001.0 - 0.5) * 0.2).collect();
        let moved = |(at, score): (usize, &f32)| score + if at % 3 == 0 { 9e-4 } else { -9e-4 };
        let rough: Vec<f32> = exact.iter().enumerate().map(moved).collect();
        let rules = Rules { alpha: 0.05, least_rows: 10, most_anchors: 3, turn_tokens: 0 };
        let floor = |rough: &[f32], loose: f64, held: &[f32]| {
            rules.floor(&mut Scores { rough, loose, exact: &mut |at| Ok(exact[at]) }, 6, held)
        };
        let (known, _) = Chance::of(&exact, 0.05, 10).unwrap().floor(6);
        // Far from the level the rough scores decide, and near it the exact ones do.
        assert!((floor(&rough, 1e-3, &[0.9]).unwrap().unwrap() - known).abs() < 0.01);
        let near = floor(&rough, 1e-3, &[known as f32 + 1e-4]).unwrap().unwrap();
        assert!((near - known).abs() < 1e-7, "{near} {known}");
        assert_eq!(floor(&rough, 1e-3, &[known as f32]), Err(Reason::VectorLane));
        assert_eq!(floor(&rough[..9], 1e-3, &[known as f32]), Ok(None));
    }
}
