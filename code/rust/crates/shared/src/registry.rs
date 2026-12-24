//! `registry.yaml`: which service may produce to and consume from which queue. The same file
//! the Python services read, compiled in.

use std::collections::{HashMap, HashSet};
use std::sync::LazyLock;

use serde_json::Value;

const SOURCE: &str = include_str!("../../../../shared/registry.yaml");

#[derive(Debug, Default)]
pub struct Permissions {
    pub produces: HashSet<String>,
    pub consumes: HashSet<String>,
}

static REGISTRY: LazyLock<HashMap<String, Permissions>> = LazyLock::new(|| {
    let doc: Value = serde_yaml_ng::from_str(SOURCE).expect("registry.yaml is not valid YAML");
    let list = |v: &Value| -> HashSet<String> {
        v.as_array()
            .into_iter()
            .flatten()
            .filter_map(|q| q.as_str().map(str::to_owned))
            .collect()
    };
    doc["services"]
        .as_object()
        .expect("registry.yaml has no services")
        .iter()
        .map(|(name, s)| {
            (name.clone(), Permissions { produces: list(&s["produces"]), consumes: list(&s["consumes"]) })
        })
        .collect()
});

pub fn permissions(service: &str) -> anyhow::Result<&'static Permissions> {
    REGISTRY
        .get(service)
        .ok_or_else(|| anyhow::anyhow!("Service '{service}' is not defined in registry.yaml"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn permissions_come_from_the_yaml() {
        let p = permissions("nudger").unwrap();
        assert!(p.produces.contains("user.nudger.request"));
        assert!(!p.produces.contains("user.api.response"));
        assert!(permissions("user_data_ingress").unwrap().consumes.is_empty());
        assert!(permissions("intruder").is_err());
    }
}
