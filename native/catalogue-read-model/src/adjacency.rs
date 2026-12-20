//! Edges of one compiled graph snapshot. Python retains interpretation and the governed read.

use std::mem::size_of;

use pyo3::prelude::*;

use crate::bitmap::Bitmap;

/// The task catalogue includes pages that have no lexical document.
#[pyclass(frozen, module = "evermatter_native")]
pub(crate) struct Admission(Bitmap);

#[pymethods]
impl Admission {
    #[new]
    fn new(py: Python<'_>) -> Self {
        py.detach(|| Self(Bitmap::default()))
    }

    fn patch(&self, py: Python<'_>, remove: Vec<u32>, add: Vec<u32>) -> Self {
        py.detach(|| {
            let mut ids = self.0.clone();
            for id in remove {
                ids.set(id, false);
            }
            for id in add {
                ids.set(id, true);
            }
            Self(ids)
        })
    }

    fn bytes_used(&self, py: Python<'_>) -> usize {
        py.detach(|| self.0.bytes())
    }
}

type Edge = (i64, Option<u32>);

/// One node and direction. A block edge names the page that holds its other end.
#[pyclass(frozen, module = "evermatter_native")]
pub(crate) struct Adjacency(Box<[Edge]>);

#[pymethods]
impl Adjacency {
    #[new]
    fn new(py: Python<'_>, rows: Vec<Edge>) -> Self {
        py.detach(|| Self(rows.into_boxed_slice()))
    }

    fn admitted(
        &self,
        py: Python<'_>,
        allow: &Admission,
        report_unread: bool,
    ) -> Option<Vec<(i64, u32)>> {
        py.detach(|| {
            let mut kept = Vec::new();
            for &(rowid, other) in &self.0 {
                if let Some(id) = other.filter(|&id| allow.0.contains(id)) {
                    kept.push((rowid, id));
                } else if report_unread {
                    // A rejected edge can still reveal an unread interpretation to the graph owner.
                    return None;
                }
            }
            Some(kept)
        })
    }

    fn bytes_used(&self, py: Python<'_>) -> usize {
        py.detach(|| self.0.len() * size_of::<Edge>())
    }
}
