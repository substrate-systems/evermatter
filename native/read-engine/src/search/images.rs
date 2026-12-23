//! The lane that ranks pictures by what they show (`find_candidates.collect_candidates`, the image part). A
//! picture counts only above the score that the best of so many unrelated pictures reaches by chance
//! (`chance_band.semantic_band`).

use std::sync::Arc;

use serde::Deserialize;

use crate::encoder::Settings;
use crate::protocol::Reason;
use crate::resident::matrix::Row;
use crate::resident::pictures::Pictures;

use super::rank;
use super::ties::{Lane, NEAR};

/// `find_candidates`: rows read per page of the lane.
const ROWS_PER_PAGE: usize = 8;
/// `chance_band._BAND_MIN_SPREAD`.
const SPREAD: f64 = 1.0e-6;

/// The encoder of image queries and the pictures' sidecar (`read_engine_search_state._images`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Images {
    /// None when the engine cannot run the worker's encoder: a vault without pictures needs none.
    pub encoder: Option<Settings>,
    pub file: String,
}

/// The lane, with each page's row in `pictures`.
pub fn lane(
    pictures: &Pictures,
    vector: &[f32],
    config: &rank::Config,
    depth: usize,
    mut held: impl FnMut(&str) -> Result<bool, Reason>,
) -> Result<Lane, Reason> {
    let scores = pictures.scores(vector).ok_or(Reason::ImageLane)?;
    if scores.iter().any(|score| !score.is_finite()) {
        return Err(Reason::ImageLane);
    }
    let level = chance_level(&scores, config.clip_semantic_alpha, config.clip_semantic_min_population)?;
    let mut order: Vec<usize> = (0..scores.len()).collect();
    order.sort_by(|one, other| scores[*other].total_cmp(&scores[*one]).then(one.cmp(other)));
    let most = depth * ROWS_PER_PAGE;
    let mut rows: Vec<Row> = Vec::new();
    for at in order {
        let score = scores[at];
        if let Some(level) = level {
            // This engine's own rounding decides about such a picture, so nobody can say what Python does.
            if (f64::from(score) - level).abs() <= f64::from(NEAR) {
                return Err(Reason::ImageLane);
            }
            if f64::from(score) < level {
                break;
            }
        }
        if rows.len() >= most && rows[most - 1].score - score > NEAR {
            break;
        }
        let path = format!("{}.md", pictures.row(at).0);
        if held(&path)? {
            rows.push(Row { path: Arc::from(path), chunk: at as i64, score });
        }
    }
    Ok(Lane::new(&rows, most, depth))
}

/// `chance_band.semantic_threshold`. None when the scores have no chance level, and then every picture counts.
fn chance_level(scores: &[f32], alpha: f64, least: usize) -> Result<Option<f64>, Reason> {
    if !(alpha > 0.0 && alpha < 1.0) || scores.len() < least.max(1) {
        return Ok(None);
    }
    let mut values: Vec<f64> = scores.iter().map(|score| f64::from(*score)).collect();
    let centre = median(&mut values);
    values.iter_mut().for_each(|value| *value = (*value - centre).abs());
    let spread = 1.4826 * median(&mut values);
    if spread < SPREAD {
        return Ok(None);
    }
    let quantile = normal_quantile((1.0 - alpha).powf(1.0 / scores.len() as f64)).ok_or(Reason::ImageLane)?;
    Ok(Some(centre + quantile * spread))
}

fn median(values: &mut [f64]) -> f64 {
    values.sort_unstable_by(f64::total_cmp);
    let middle = values.len() / 2;
    if values.len() % 2 == 1 { values[middle] } else { (values[middle - 1] + values[middle]) / 2.0 }
}

/// `statistics.NormalDist().inv_cdf` (algorithm AS241) for the upper tail, which holds every level that chance
/// sets here. None outside it.
#[allow(clippy::excessive_precision)] // the digits as the published algorithm and Python write them
fn normal_quantile(p: f64) -> Option<f64> {
    const ABOVE: [f64; 8] = [
        7.745_450_142_783_414_076_40e-4,
        2.272_384_498_926_918_458_33e-2,
        2.417_807_251_774_506_117_70e-1,
        1.270_458_252_452_368_382_58e0,
        3.647_848_324_763_204_605_04e0,
        5.769_497_221_460_691_405_50e0,
        4.630_337_846_156_545_295_90e0,
        1.423_437_110_749_683_577_34e0,
    ];
    const BELOW: [f64; 8] = [
        1.050_750_071_644_416_843_24e-9,
        5.475_938_084_995_344_946_00e-4,
        1.519_866_656_361_645_719_66e-2,
        1.481_039_764_274_800_745_90e-1,
        6.897_673_349_851_000_045_50e-1,
        1.676_384_830_183_803_849_40e0,
        2.053_191_626_637_758_821_87e0,
        1.0,
    ];
    let tail = (-(1.0 - p).ln()).sqrt();
    let at = tail - 1.6;
    let sum = |terms: [f64; 8]| terms.into_iter().reduce(|sum, term| sum * at + term).unwrap_or(0.0);
    (p - 0.5 > 0.425 && tail <= 5.0).then(|| sum(ABOVE) / sum(BELOW))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A level a hair too high hides a picture that Python shows. The expected values are Python's own.
    #[test]
    fn the_chance_level_is_pythons() {
        for (p, expected) in [(0.99f64.powf(1.0 / 50.0), 3.538785045255602), (0.99f64.powf(1.0 / 9000.0), 4.731068920870169), (0.96, 1.7506860712521695)] {
            assert!((normal_quantile(p).unwrap() - expected).abs() < 1e-12, "{p}");
        }
        assert_eq!(normal_quantile(0.9), None);
        let scores: Vec<f32> = (0..60).map(|at| (at * 37 % 61) as f32 / 100.0).collect();
        let level = chance_level(&scores, 0.01, 50).unwrap().unwrap();
        assert!((level - 1.1292176248004206).abs() < 1e-9, "{level}");
        assert_eq!(chance_level(&scores, 0.01, 61), Ok(None));
        assert_eq!(chance_level(&[0.25; 60], 0.01, 50), Ok(None));
        assert_eq!(chance_level(&scores, 0.0, 50), Ok(None));
    }
}
