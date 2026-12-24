//! The owner's `review_memory` in the modes that read pages and nothing else: `provenance` and `evolution`.
//!
//! Python is the oracle: `commands.op_review_memory`. The worker computes the frame's `state.review` with its own
//! constants (`read_engine_review_state.review_frame_state`).

mod claims;
mod copies;
mod evolution;
mod markdown;
pub(crate) mod page;
mod provenance;
pub(crate) mod request;
mod upkeep;

pub use request::{admit, serve, Admitted};
