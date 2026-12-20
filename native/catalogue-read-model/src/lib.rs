//! An immutable recall catalogue and its admitted subsets. Python supplies the rows and all release decisions.

mod adjacency;
mod bitmap;
mod catalogue;
mod rows;
mod selection;
mod statistics;

use std::cmp::Reverse;
use std::collections::{BTreeMap, BinaryHeap};
use std::sync::Arc;

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use catalogue::{Row, Snapshot};
use selection::{RankQuery, Selected, UnitRow};

type TermId = u32;

#[derive(Debug)]
enum Error {
    DuplicateId,
    DuplicatePath,
    Counts,
    TermIds,
    Snapshot,
    RemovedIds,
    Score,
}

impl From<Error> for PyErr {
    fn from(error: Error) -> Self {
        PyValueError::new_err(match error {
            Error::DuplicateId => "catalogue input repeats a page ID",
            Error::DuplicatePath => "catalogue input repeats a page path",
            Error::Counts => "catalogue counts are inconsistent or outside the supported range",
            Error::TermIds => "catalogue term IDs are exhausted",
            Error::Snapshot => {
                "selection must belong to this catalogue or its immediate predecessor"
            }
            Error::RemovedIds => {
                "remove every previously admitted ID changed by the catalogue patch"
            }
            Error::Score => "catalogue scores and the IDF floor must be finite",
        })
    }
}

/// One pinned catalogue. Patches share unchanged rows and posting containers.
#[pyclass(frozen, module = "evermatter_native")]
struct Catalogue(Arc<Snapshot>);

#[pymethods]
impl Catalogue {
    #[new]
    fn new(py: Python<'_>, rows: Vec<Row>) -> PyResult<Self> {
        py.detach(|| {
            Snapshot::default()
                .patch(Vec::new(), rows)
                .map(|snapshot| Self(Arc::new(snapshot)))
        })
        .map_err(Into::into)
    }

    fn patch(&self, py: Python<'_>, removed_ids: Vec<u32>, rows: Vec<Row>) -> PyResult<Self> {
        py.detach(|| {
            self.0
                .patch(removed_ids, rows)
                .map(|snapshot| Self(Arc::new(snapshot)))
        })
        .map_err(Into::into)
    }

    fn title_paths(
        &self,
        py: Python<'_>,
        ids: Vec<u32>,
        vault_scope: bool,
        term_units: Vec<UnitRow>,
    ) -> Vec<String> {
        py.detach(|| Selected::title_paths(&self.0, ids, vault_scope, term_units))
    }

    fn admit(&self, py: Python<'_>, ids: Vec<u32>, vault_scope: bool) -> PyResult<Selection> {
        py.detach(|| {
            Selected::admit(self.0.clone(), ids, vault_scope)
                .map(|selected| Selection(Arc::new(selected)))
        })
        .map_err(Into::into)
    }

    fn advance(
        &self,
        py: Python<'_>,
        previous_selection: &Selection,
        remove_ids: Vec<u32>,
        add_ids: Vec<u32>,
    ) -> PyResult<Selection> {
        py.detach(|| {
            Selected::advance(self.0.clone(), &previous_selection.0, remove_ids, add_ids)
                .map(|selected| Selection(Arc::new(selected)))
        })
        .map_err(Into::into)
    }

    /// Logical payload bytes by structure, without allocator overhead.
    fn bytes_by_structure(&self, py: Python<'_>) -> BTreeMap<&'static str, usize> {
        py.detach(|| self.0.bytes_by_structure())
    }
}

/// The admitted documents and statistics of one scope and catalogue.
#[pyclass(frozen, module = "evermatter_native")]
struct Selection(Arc<Selected>);

#[pymethods]
impl Selection {
    #[getter]
    fn pages(&self, py: Python<'_>) -> u64 {
        py.detach(|| self.0.counts.pages)
    }

    #[getter]
    fn average_length(&self, py: Python<'_>) -> f64 {
        py.detach(|| self.0.counts.average_length())
    }

    fn document_frequencies(&self, py: Python<'_>, terms: Vec<String>) -> BTreeMap<String, u64> {
        py.detach(|| self.0.document_frequencies(terms))
    }

    fn histogram(&self, py: Python<'_>) -> BTreeMap<u64, u64> {
        py.detach(|| self.0.counts.histogram())
    }

    #[allow(clippy::too_many_arguments)] // The Python boundary names the existing admitted ranking filters.
    #[pyo3(signature = (
        tokens, k, idf_floor, min_matched_terms=1, term_units=None, corroboration_tokens=None,
        corroboration_groups=None, exclude_navigation=false, exclude_raw=false, allowed_ids=None,
    ))]
    fn rank(
        &self,
        py: Python<'_>,
        tokens: Vec<String>,
        k: isize,
        idf_floor: f64,
        min_matched_terms: i64,
        term_units: Option<Vec<UnitRow>>,
        corroboration_tokens: Option<Vec<String>>,
        corroboration_groups: Option<Vec<Vec<String>>>,
        exclude_navigation: bool,
        exclude_raw: bool,
        allowed_ids: Option<Vec<u32>>,
    ) -> PyResult<Vec<(String, f64)>> {
        py.detach(|| {
            self.0.rank(RankQuery {
                tokens,
                k,
                idf_floor,
                min_matched_terms,
                term_units,
                corroboration_tokens,
                corroboration_groups,
                exclude_navigation,
                exclude_raw,
                allowed_ids,
            })
        })
        .map_err(Into::into)
    }

    fn carry(&self, py: Python<'_>, token: &str) -> Carry {
        py.detach(|| Carry(self.0.carry(token)))
    }

    #[pyo3(signature = (tokens, exclude_navigation=false, exclude_raw=false))]
    fn term_paths(
        &self,
        py: Python<'_>,
        tokens: Vec<String>,
        exclude_navigation: bool,
        exclude_raw: bool,
    ) -> Vec<Vec<String>> {
        py.detach(|| self.0.term_paths(tokens, exclude_navigation, exclude_raw))
    }

    /// Logical payload bytes of the admitted set, excluding the catalogue it shares.
    fn bytes_by_structure(&self, py: Python<'_>) -> BTreeMap<&'static str, usize> {
        py.detach(|| self.0.bytes_by_structure())
    }
}

/// One stem at a time. Python can reject any page on its live lifecycle check.
#[pyclass(module = "evermatter_native")]
struct Carry(BinaryHeap<Reverse<(i64, u32)>>);

#[pymethods]
impl Carry {
    fn take(&mut self, py: Python<'_>, count: usize) -> Vec<u32> {
        py.detach(|| {
            std::iter::from_fn(|| self.0.pop().map(|Reverse((_, id))| id))
                .take(count)
                .collect()
        })
    }
}

#[pymodule(gil_used = false)]
fn evermatter_native(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_class::<adjacency::Admission>()?;
    module.add_class::<adjacency::Adjacency>()?;
    module.add_class::<Catalogue>()?;
    module.add_class::<Carry>()?;
    module.add_class::<rows::Rows>()?;
    module.add_class::<rows::Entries>()?;
    module.add_class::<Selection>()?;
    Ok(())
}
