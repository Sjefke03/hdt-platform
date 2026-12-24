//! Everything the HDT services share: the RabbitMQ bus with its zero-trust registry,
//! the Postgres pool, configuration, time formatting and the VVUQ scoring maths.

pub mod bus;
pub mod config;
pub mod db;
pub mod evaluator;
pub mod http;
pub mod json;
pub mod registry;
pub mod time;

pub use anyhow::{anyhow, bail, Context, Result};
pub use serde_json::{json, Map, Value};

/// One log line, in the format the Python services use.
#[macro_export]
macro_rules! log {
    ($level:literal, $($arg:tt)*) => {
        println!("{}  {:<8}  {}", $crate::time::clock(), $level, format_args!($($arg)*))
    };
}
