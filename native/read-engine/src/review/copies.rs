//! Whether rows can change place in a topic's search.
//!
//! A review names chains in the order of the hits. It hands back a search whose rows could change that order.

use std::path::Path;
use std::sync::Arc;

use crate::protocol::{Reason, Request};
use crate::read::Reader;
use crate::resident::matrix;
use crate::resident::pictures::Pictures;
use crate::resident::Resident;
use crate::search::pages::Pages;
use crate::search::semantic::{Meaning, ROWS_PER_PAGE};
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

/// Refuses when a vector or picture lane can rank pages in another order. Include one page beyond the search limit.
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
        if lane.open() {
            return Err(Reason::VectorLane);
        }
    }
    if let (Some(pictures), Some(vector)) = (&pictures, pictured) {
        let lane = images::lane(pictures, vector, &search.ranking, false, depth, |path| pages.recalled(path))?;
        if lane.open() {
            return Err(Reason::ImageLane);
        }
    }
    Ok(())
}
