//! Catalogue fields that are independent of postings, including pages without a text row.

use std::mem::{size_of, size_of_val};
use std::sync::Arc;

use pyo3::prelude::*;
use rpds::HashTrieMapSync;

type Map<T> = HashTrieMapSync<Arc<str>, Arc<T>>;

fn replace<T>(
    map: &mut Map<T>,
    bytes: &mut usize,
    path: String,
    value: Option<T>,
    payload: fn(&T) -> usize,
) {
    let width = size_of::<(Arc<str>, Arc<T>, T)>() + path.len();
    if let Some(old) = map.get(path.as_str()) {
        *bytes -= width + payload(old);
    }
    if let Some(row) = value {
        *bytes += width + payload(&row);
        map.insert_mut(Arc::from(path), Arc::new(row));
    } else {
        map.remove_mut(path.as_str());
    }
}

fn optional(s: &Option<String>) -> usize {
    s.as_ref().map_or(0, String::len)
}

// The identity's path framing is computed only for a caller that reads the row.
type Page = (
    Option<String>,
    Option<String>,
    i64,
    i64,
    i64,
    Option<Vec<u8>>,
    i64,
    Option<String>,
    i64,
);
type Change = (String, Option<Page>, Option<String>);

#[derive(Clone, Default)]
#[pyclass(frozen, module = "evermatter_native")]
pub(crate) struct Rows {
    pages: Map<Page>,
    revisions: Map<String>,
    bytes: usize,
}

#[pymethods]
impl Rows {
    #[new]
    fn new(py: Python<'_>) -> Self {
        py.detach(Self::default)
    }

    fn patch(&self, py: Python<'_>, changes: Vec<Change>) -> Self {
        py.detach(|| {
            let mut next = self.clone();
            for (path, page, revision) in changes {
                replace(&mut next.pages, &mut next.bytes, path.clone(), page, |p| {
                    optional(&p.0)
                        + optional(&p.1)
                        + p.5.as_ref().map_or(0, Vec::len)
                        + optional(&p.7)
                });
                replace(
                    &mut next.revisions,
                    &mut next.bytes,
                    path,
                    revision,
                    String::len,
                );
            }
            next
        })
    }

    fn pool_rowids(
        &self,
        py: Python<'_>,
        paths: Vec<String>,
        vault_scope: bool,
    ) -> std::collections::HashMap<i64, String> {
        py.detach(|| {
            paths
                .into_iter()
                .filter_map(|path| {
                    let (_, _, vault, kb, _, _, rowid, _, _) = **self.pages.get(path.as_str())?;
                    let included = if vault_scope { vault } else { kb };
                    (included == 1).then_some((rowid, path))
                })
                .collect()
        })
    }

    fn page(&self, py: Python<'_>, path: &str) -> Option<Page> {
        py.detach(|| self.pages.get(path).map(|p| p.as_ref().clone()))
    }

    fn revision(&self, py: Python<'_>, path: &str) -> Option<String> {
        py.detach(|| self.revisions.get(path).map(|r| r.as_ref().clone()))
    }

    fn paths(&self, py: Python<'_>, revisions: bool) -> Vec<String> {
        py.detach(|| {
            let mut paths: Vec<_> = if revisions {
                self.revisions.iter().map(|(p, _)| p.to_string()).collect()
            } else {
                self.pages.iter().map(|(p, _)| p.to_string()).collect()
            };
            paths.sort_unstable();
            paths
        })
    }

    fn count(&self, py: Python<'_>, revisions: bool) -> usize {
        py.detach(|| {
            if revisions {
                self.revisions.size()
            } else {
                self.pages.size()
            }
        })
    }

    fn bytes_used(&self, py: Python<'_>) -> usize {
        py.detach(|| self.bytes)
    }
}

type Entry = (String, String, Option<String>, String, String, String);

#[derive(Clone, Default)]
#[pyclass(frozen, module = "evermatter_native")]
pub(crate) struct Entries {
    rows: Map<Vec<Entry>>,
    bytes: usize,
}

#[pymethods]
impl Entries {
    #[new]
    fn new(py: Python<'_>) -> Self {
        py.detach(Self::default)
    }

    fn patch(&self, py: Python<'_>, changes: Vec<(String, Vec<Entry>)>) -> Self {
        py.detach(|| {
            let mut next = self.clone();
            for (path, entries) in changes {
                let value = (!entries.is_empty()).then_some(entries);
                replace(&mut next.rows, &mut next.bytes, path, value, |rows| {
                    size_of_val(rows.as_slice())
                        + rows
                            .iter()
                            .map(|e| {
                                e.0.len()
                                    + e.1.len()
                                    + optional(&e.2)
                                    + e.3.len()
                                    + e.4.len()
                                    + e.5.len()
                            })
                            .sum::<usize>()
                });
            }
            next
        })
    }

    fn rows_for(&self, py: Python<'_>, path: &str) -> Option<Vec<Entry>> {
        py.detach(|| self.rows.get(path).map(|rows| rows.as_ref().clone()))
    }

    fn paths(&self, py: Python<'_>) -> Vec<String> {
        py.detach(|| self.rows.iter().map(|(p, _)| p.to_string()).collect())
    }

    fn count(&self, py: Python<'_>) -> usize {
        py.detach(|| self.rows.size())
    }

    fn bytes_used(&self, py: Python<'_>) -> usize {
        py.detach(|| self.bytes)
    }
}
