//! executable_manager: the catalogue of models and services.

mod registry;
mod store;

use hdt_shared::bus::{Bus, Msg};
use hdt_shared::db::{self, Db};
use hdt_shared::json::Get;
use hdt_shared::{json, Result, Value};

#[derive(Clone)]
struct Manager {
    bus: Bus,
    db: Db,
}

impl Manager {
    async fn handle(self, mut msg: Msg) -> Result<()> {
        match msg.queue.as_str() {
            "executable.manager.request" => self.lookup(msg).await,
            "user.executable.request" => {
                let id = correlation(&msg.payload);
                let c = self.db.get().await?;
                let (message, body) = if msg.message == "list_services" {
                    ("user_service_response", json!({"services": store::list_services(&c).await?, "correlation_id": id}))
                } else {
                    let list = store::list_executables(&c).await?;
                    ("user_executable_response", json!({"executables": list, "correlation_id": id}))
                };
                drop(c);
                self.bus.publish("user.executable.response", message, body).await
            }
            "management.executable.request" => self.management(msg).await,
            "management.executable.upload" => {
                let manifest = msg.extra.remove("manifest").unwrap_or_default();
                let mut c = self.db.get().await?;
                match store::upsert_executable(&mut c, &manifest).await {
                    Ok(version) => {
                        let list = store::list_executables(&c).await?;
                        self.catalogue(json!({"status": "ok", "executables": list, "version_id": version})).await
                    }
                    Err(e) if db::is_transient(&e) => Err(e),
                    Err(e) => {
                        let body = json!({"status": "error", "error": db::message(&e)});
                        self.bus.publish("management.executable.response", "model_upload_error", body).await
                    }
                }
            }
            _ => {
                let manifest = msg.extra.remove("service_manifest").unwrap_or_default();
                let id = msg.extra.text("correlation_id").unwrap_or_default();
                let saved = store::upsert_service(&mut self.db.get().await?, &manifest).await;
                let (message, body) = match saved {
                    Ok(version) => {
                        ("service_registered", json!({"status": "ok", "version_id": version, "correlation_id": id}))
                    }
                    Err(e) if db::is_transient(&e) => return Err(e),
                    Err(e) => (
                        "service_upload_error",
                        json!({"status": "error", "error": db::message(&e), "correlation_id": id}),
                    ),
                };
                self.bus.publish("management.service.response", message, body).await
            }
        }
    }

    /// A runner asking which image a model is.
    async fn lookup(&self, msg: Msg) -> Result<()> {
        let c = self.db.get().await?;
        let answer = match msg.payload.text("executable_id") {
            Some(id) => store::get_executable(&c, id).await?.unwrap_or_else(|| json!({"status": "not_found"})),
            None => json!({"executables": store::list_executables(&c).await?}),
        };
        drop(c);
        if msg.has_reply_to() {
            self.bus.reply(&msg, "executable_manager_response", answer).await
        } else {
            self.bus.publish("executable.manager.response", "executable_manager_response", answer).await
        }
    }

    async fn management(&self, msg: Msg) -> Result<()> {
        let c = self.db.get().await?;
        let id = correlation(&msg.payload);
        let models = store::list_executables(&c).await?;
        let mut body = json!({"status": "ok", "executables": models, "version_id": null});
        match msg.message.as_str() {
            "list_services" => {
                body["services"] = store::list_services(&c).await?.into();
                body["correlation_id"] = id;
            }
            "list_executables" => body["correlation_id"] = id,
            "registry_check" => {
                drop(c); // no connection held while the registry answers
                let mut status = registry::status(models).await;
                body["registry_check"] = true.into();
                for (to, from) in
                    [("executables_with_status", "executables_with_status"), ("orphans", "orphans"), ("registry_error", "error")]
                {
                    body[to] = status[from].take();
                }
                body["correlation_id"] = id;
            }
            _ => {}
        }
        self.catalogue(body).await
    }

    async fn catalogue(&self, body: Value) -> Result<()> {
        self.bus.publish("management.executable.response", "management_executable_response", body).await
    }
}

fn correlation(payload: &Value) -> Value {
    payload.get("correlation_id").cloned().unwrap_or_else(|| "".into())
}

#[tokio::main]
async fn main() -> Result<()> {
    let bus = Bus::connect("executable_manager").await?;
    let me = Manager { bus: bus.clone(), db: Db::from_env()? };
    let queues = [
        "executable.manager.request",
        "user.executable.request",
        "management.executable.request",
        "management.executable.upload",
        "management.service.upload",
    ];
    bus.serve(&queues, 32, move |msg| me.clone().handle(msg)).await
}
