//! Environment configuration. Names and defaults match `code/shared/config.py`.

use std::str::FromStr;

pub fn var(name: &str, default: &str) -> String {
    std::env::var(name).unwrap_or_else(|_| default.to_owned())
}

/// A numeric setting; a value that does not parse is a startup error, not a silent default.
pub fn num<T: FromStr>(name: &str, default: T) -> T {
    match std::env::var(name) {
        Ok(v) => v
            .trim()
            .parse()
            .unwrap_or_else(|_| panic!("{name}={v:?} is not a valid number")),
        Err(_) => default,
    }
}

pub fn flag(name: &str) -> bool {
    matches!(var(name, "").to_lowercase().as_str(), "1" | "true" | "yes")
}

/// This container's identity: Docker gives each scaled replica a unique HOSTNAME.
pub fn instance_id() -> String {
    std::env::var("HOSTNAME")
        .ok()
        .filter(|h| !h.is_empty())
        .unwrap_or_else(|| uuid::Uuid::new_v4().simple().to_string()[..12].to_owned())
}
