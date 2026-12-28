//! Compares the registered models with what the image registry actually holds.

use std::collections::HashSet;
use std::time::Duration;

use hdt_shared::json::Get;
use hdt_shared::{config, json, Result, Value};

/// (name, tag) of an image reference, without its registry host.
fn parse_image(uri: &str) -> (&str, &str) {
    let path = uri.split_once('/').map_or(uri, |(_, path)| path);
    let (name, tag) = path.split_once(':').unwrap_or((path, ""));
    (name, if tag.is_empty() { "latest" } else { tag })
}

async fn fetch(http: &reqwest::Client, url: String) -> Result<Value> {
    let r = http.get(url).send().await?;
    Ok(if r.status() == 200 { r.json().await? } else { Value::Null })
}

/// Adds `in_registry` and `registry_tag` to each model, and lists images no model uses.
pub async fn status(models: Vec<Value>) -> Value {
    let base = config::var("REGISTRY_URL", "http://executable_registry:5000");
    // The registry is on the platform's own network, never behind a proxy.
    let http = reqwest::Client::builder().timeout(Duration::from_secs(5)).no_proxy().build().unwrap_or_default();
    let catalog = match fetch(&http, format!("{base}/v2/_catalog")).await {
        Ok(c) => c,
        Err(e) => {
            return json!({"error": format!("Registry unreachable: {e}"), "executables_with_status": [], "orphans": []})
        }
    };
    let mut checks = tokio::task::JoinSet::new();
    let mut used = HashSet::new();
    for (i, mut model) in models.into_iter().enumerate() {
        let (name, tag) = parse_image(model.text("image_uri").unwrap_or_default());
        let (name, tag) = (name.to_owned(), tag.to_owned());
        used.insert(name.clone());
        let (http, base) = (http.clone(), base.clone());
        checks.spawn(async move {
            let tags = fetch(&http, format!("{base}/v2/{name}/tags/list")).await.unwrap_or_default();
            model["in_registry"] = tags.arr("tags").iter().any(|t| *t == tag).into();
            model["registry_tag"] = tag.into();
            (i, model)
        });
    }
    let mut checked = checks.join_all().await;
    checked.sort_by_key(|(i, _)| *i);
    let checked: Vec<Value> = checked.into_iter().map(|(_, m)| m).collect();
    let orphans: Vec<&Value> =
        catalog.arr("repositories").iter().filter(|r| !r.as_str().is_some_and(|r| used.contains(r))).collect();
    json!({"executables_with_status": checked, "orphans": orphans})
}

#[cfg(test)]
mod tests {
    #[test]
    fn image_references() {
        assert_eq!(super::parse_image("reg:5000/edes-cgm:1.0.0"), ("edes-cgm", "1.0.0"));
        assert_eq!(super::parse_image("edes-cgm"), ("edes-cgm", "latest"));
    }
}
