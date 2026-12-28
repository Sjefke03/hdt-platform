//! The `sbml` executable format: a model document and a declarative binding, run in process.
//!
//! See `documentation/v4/executable-formats.md` for the format itself. This crate holds the
//! engine (reading a document, building its equations, integrating, fitting) and the format's run
//! path on top of it.

pub mod cache;
pub mod fit;
pub mod fixtures;
pub mod instance;
pub mod math;
pub mod model;
pub mod parse;
pub mod run;
pub mod script;

pub use cache::run_sbml;
pub use instance::{load, Instance, Method, Settings, TimeCourse};

/// `sha256:<hex>` of a document, the same value `executable_manager` stores on upload and the
/// key a compiled model is cached under.
pub fn checksum(document: &str) -> String {
    use sha2::{Digest, Sha256};
    let mut hasher = Sha256::new();
    hasher.update(document.as_bytes());
    format!("sha256:{:x}", hasher.finalize())
}
