//! Whether copies of one text or of one picture compete for a place in a topic's search.
//!
//! The worker ranks two copies in either order. A search shows both of them, so it takes them by path. A review names
//! chains in the order of the hits, and there another order of two copies is another reply.

use std::path::Path;
use std::sync::Arc;

use crate::protocol::{Reason, Request};
use crate::read::Reader;
use crate::resident::matrix::{self, Row};
use crate::resident::pictures::Pictures;
use crate::resident::Resident;
use crate::search::pages::Pages;
use crate::search::semantic::{Meaning, ROWS_PER_PAGE};
use crate::search::ties::Lane;
use crate::search::{self, images};
use crate::store::Window;

/// The pictures that the search ranked, which it has loaded.
pub fn pictures(
    window: &mut Window,
    request: &Request,
    admitted: &search::Admitted,
    resident: &Arc<Resident>,
) -> Result<Option<Arc<Pictures>>, Reason> {
    let control = window.control();
    let images = admitted.search.images.as_ref();
    images.map_or(Ok(None), |images| search::pictures(window, request, resident, images, &control))
}

/// Refuses when two pages stand side by side in a lane of the search by copies of one text or picture. One page more
/// than the search takes is looked at, because a copy can also stand right behind the last one.
pub fn apart(
    window: &Window,
    reader: &Reader,
    pages: &Pages,
    request: &Request,
    admitted: &search::Admitted,
    pictures: Option<Arc<Pictures>>,
    resident: &Arc<Resident>,
) -> Result<(), Reason> {
    let search::Admitted { search, query, vector, pictured, .. } = admitted;
    let depth = search.ranking.depth(query.pool) + 1;
    if let (Some(vectors), Some(vector)) = (&search.vectors, vector) {
        let name = Path::new(&vectors.sidecar.file);
        let sidecar = window.opened(name)?;
        let matrix = resident.pages(sidecar, &request.store, name, vectors.sidecar.width(sidecar)?, reader.control)?;
        let withheld = vectors.sidecar.withheld(reader.conn, sidecar, reader.control)?;
        let most = depth * ROWS_PER_PAGE;
        let near = matrix.nearest(vector, most, |path| Ok(!withheld.contains(path) && pages.recalled(path)?))?;
        let (near, most) = matrix::decisive(near, most);
        let meaning = Meaning { sidecar, matrix, query: vector, withheld };
        let lane = meaning.lane(&near, most, near.len(), depth, reader.control)?;
        for (one, other) in level(&lane) {
            if !matrix::copies(sidecar, &[one, other], reader.control)?.is_empty() {
                return Err(Reason::VectorLane);
            }
        }
    }
    if let (Some(pictures), Some(vector)) = (&pictures, pictured) {
        let lane = images::lane(pictures, vector, &search.ranking, false, depth, |path| pages.recalled(path))?;
        if level(&lane).iter().any(|(one, other)| pictures.copies(one.chunk as usize, other.chunk as usize)) {
            return Err(Reason::ImageLane);
        }
    }
    Ok(())
}

/// The best rows of the pages that stand side by side with one score. A search settles or refuses those that are no
/// copies itself.
fn level(lane: &Lane) -> Vec<(Row, Row)> {
    let row = |path: &String| {
        let (chunk, score) = *lane.best.get(path)?;
        Some(Row { path: Arc::from(path.as_str()), chunk, score })
    };
    let pairs = lane.ranking.windows(2).filter_map(|pair| Some((row(&pair[0])?, row(&pair[1])?)));
    pairs.filter(|(one, other)| one.score == other.score).collect()
}
