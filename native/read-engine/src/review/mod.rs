//! The owner's `review_memory` in the modes that read pages and nothing else: `provenance` and `evolution`.
//!
//! Python is the oracle: `commands.op_review_memory`. The worker computes the frame's `state.review` with its own
//! constants (`read_engine_review_state.review_frame_state`).

mod activation;
mod audited;
pub(crate) mod backlog;
mod claims;
mod context;
mod copies;
pub(crate) mod decisions;
mod dispositions;
mod evolution;
mod imports;
mod item;
pub(crate) mod markdown;
pub(crate) mod page;
mod provenance;
pub(crate) mod queue;
mod relations;
pub(crate) mod request;
pub(crate) mod stale;
mod upkeep;

pub use request::{admit, serve, Admitted};
