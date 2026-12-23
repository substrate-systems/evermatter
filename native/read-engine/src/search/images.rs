//! The lane that ranks pictures by what they show (`find_candidates.collect_candidates`, the image part). A
//! picture counts only above the score that the best of so many unrelated pictures reaches by chance
//! (`chance_band.semantic_band`).

use std::sync::Arc;

use serde::Deserialize;

use crate::encoder::Settings;
use crate::protocol::Reason;
use crate::recall::band::Chance;
use crate::resident::matrix::Row;
use crate::resident::pictures::Pictures;

use super::rank;
use super::ties::{Lane, NEAR};

/// `find_candidates`: rows read per page of the lane.
const ROWS_PER_PAGE: usize = 8;

/// The encoder of image queries and the pictures' sidecar (`read_engine_search_state._images`).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Images {
    /// None when the engine cannot run the worker's encoder: a vault without pictures needs none.
    pub encoder: Option<Settings>,
    pub file: String,
}

/// The lane, with each page's row in `pictures`. In a search for pictures only, `alone`, every picture counts.
pub fn lane(
    pictures: &Pictures,
    vector: &[f32],
    config: &rank::Config,
    alone: bool,
    depth: usize,
    mut held: impl FnMut(&str) -> Result<bool, Reason>,
) -> Result<Lane, Reason> {
    let scores = pictures.scores(vector).ok_or(Reason::ImageLane)?;
    if scores.iter().any(|score| !score.is_finite()) {
        return Err(Reason::ImageLane);
    }
    let alpha = if alone { 0.0 } else { config.clip_semantic_alpha };
    // Without a level every picture counts.
    let level = Chance::of(&scores, alpha, config.clip_semantic_min_population).map(|chance| chance.floor(scores.len()).0);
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
    let place = |at: usize| rows[at].chunk as usize;
    Ok(Lane::new(&rows, |at| pictures.copies(place(at - 1), place(at)), most, depth))
}
