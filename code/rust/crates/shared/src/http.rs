//! What the two API gateways share: matching replies to waiting requests, the `/responses`
//! ring buffer, and FastAPI-shaped request validation (clients read those 422 bodies).

use std::collections::{HashMap, VecDeque};
use std::future::IntoFuture;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use axum::body::Bytes;
use axum::extract::rejection::QueryRejection;
use axum::extract::{DefaultBodyLimit, FromRequestParts, Query};
use axum::http::{request::Parts, StatusCode};
use axum::response::{IntoResponse, Response};
use axum::{Json, Router};
use serde_json::{json, Value};
use tokio::sync::oneshot;

use crate::bus::{Bus, Msg};
use crate::json::Obj;
use crate::{config, log, time};

/// An HTTP error with FastAPI's `{"detail": ...}` body.
#[derive(Debug)]
pub struct ApiError(pub StatusCode, pub Value);

impl ApiError {
    pub fn new(status: u16, detail: impl Into<Value>) -> Self {
        ApiError(StatusCode::from_u16(status).unwrap_or(StatusCode::INTERNAL_SERVER_ERROR), detail.into())
    }
}

impl IntoResponse for ApiError {
    fn into_response(self) -> Response {
        (self.0, Json(json!({"detail": self.1}))).into_response()
    }
}

impl From<anyhow::Error> for ApiError {
    fn from(e: anyhow::Error) -> Self {
        log!("ERROR", "HTTP     {e:#}");
        ApiError::new(500, "Internal Server Error")
    }
}

/// The gateway's half of the bus: requests go out, replies are matched by correlation id.
pub struct Gateway {
    pub bus: Bus,
    waiting: Mutex<HashMap<String, oneshot::Sender<Arc<Value>>>>,
    log: Mutex<VecDeque<Received>>,
    log_size: usize,
}

struct Received {
    queue: String,
    message: String,
    payload: Arc<Value>,
    received_at: String,
}

impl Gateway {
    pub fn new(bus: Bus, log_size: usize) -> Arc<Self> {
        Arc::new(Gateway { bus, waiting: Mutex::default(), log: Mutex::default(), log_size })
    }

    /// Publish and wait for the reply carrying `correlation_id`. None on timeout.
    pub async fn ask(
        &self,
        id: &str,
        timeout: Duration,
        queue: &str,
        body: &Value,
    ) -> anyhow::Result<Option<Arc<Value>>> {
        let (tx, rx) = oneshot::channel();
        self.waiting.lock().unwrap().insert(id.to_owned(), tx);
        let sent = self.bus.publish_body(queue, body).await;
        let reply = match sent {
            Ok(()) => tokio::time::timeout(timeout, rx).await.ok().and_then(Result::ok),
            Err(_) => None,
        };
        self.waiting.lock().unwrap().remove(id);
        sent.map(|()| reply)
    }

    /// Record a reply and hand it to its caller, if one is waiting.
    pub fn receive(&self, msg: Msg) {
        let payload = Arc::new(msg.payload);
        let waiter = payload["correlation_id"]
            .as_str()
            .and_then(|id| self.waiting.lock().unwrap().remove(id));
        let mut log = self.log.lock().unwrap();
        log.push_front(Received {
            queue: msg.queue,
            message: msg.message,
            payload: payload.clone(),
            received_at: time::iso(time::now()),
        });
        log.truncate(self.log_size);
        drop(log);
        if let Some(tx) = waiter {
            let _ = tx.send(payload);
        }
    }

    pub fn responses(&self) -> Value {
        self.log
            .lock()
            .unwrap()
            .iter()
            .map(|r| {
                json!({"queue": r.queue, "message": r.message, "payload": &*r.payload,
                       "received_at": r.received_at})
            })
            .collect()
    }

    /// Serve HTTP and consume replies until SIGTERM or until either side fails.
    pub async fn run(self: Arc<Self>, app: Router, queues: &[&str], port: u16) -> anyhow::Result<()> {
        let app = app
            // Ontology uploads run to megabytes.
            .layer(DefaultBodyLimit::max(64 << 20))
            .fallback(|| async { ApiError::new(404, "Not Found") })
            .method_not_allowed_fallback(|| async { ApiError::new(405, "Method Not Allowed") });
        let listener = tokio::net::TcpListener::bind(("0.0.0.0", config::num("HTTP_PORT", port))).await?;
        let me = self.clone();
        tokio::select! {
            r = axum::serve(listener, app).into_future() => Ok(r?),
            r = self.bus.serve(queues, 64, move |msg| { me.receive(msg); std::future::ready(Ok(())) }) => r,
        }
    }
}

/// `/a/{x}?q=1` parameters with FastAPI's coercion errors.
pub struct Params(HashMap<String, String>);

impl<S: Send + Sync> FromRequestParts<S> for Params {
    type Rejection = QueryRejection;
    async fn from_request_parts(parts: &mut Parts, state: &S) -> Result<Self, Self::Rejection> {
        Ok(Params(Query::from_request_parts(parts, state).await?.0))
    }
}

impl Params {
    pub fn opt(&self, key: &str) -> Option<&str> {
        self.0.get(key).map(String::as_str)
    }
    pub fn str(&self, key: &str, default: &str) -> String {
        self.opt(key).unwrap_or(default).to_owned()
    }
    pub fn required(&self, key: &str) -> Result<String, ApiError> {
        self.opt(key)
            .map(str::to_owned)
            .ok_or_else(|| ApiError::new(422, json!([issue("missing", &["query", key], "Field required", Value::Null)])))
    }
    pub fn int(&self, key: &str, default: i64) -> Result<i64, ApiError> {
        let Some(raw) = self.opt(key) else { return Ok(default) };
        raw.trim().parse().map_err(|_| {
            let msg = "Input should be a valid integer, unable to parse string as an integer";
            ApiError::new(422, json!([issue("int_parsing", &["query", key], msg, raw.into())]))
        })
    }
}

fn issue(kind: &str, loc: &[&str], msg: &str, input: Value) -> Value {
    json!({"type": kind, "loc": loc, "msg": msg, "input": input})
}

/// Reads fields out of a JSON body, collecting every problem before failing, as pydantic does.
pub struct Fields {
    input: Obj,
    issues: Vec<Value>,
    /// Where `input` is: `["body"]` for a request body, empty for a manifest inside one.
    at: Vec<Value>,
}

impl Fields {
    pub fn body(bytes: &Bytes) -> Result<Fields, ApiError> {
        let fail = |v: Value| Err(ApiError::new(422, json!([v])));
        if bytes.is_empty() {
            return fail(issue("missing", &["body"], "Field required", Value::Null));
        }
        match serde_json::from_slice(bytes) {
            Ok(Value::Object(input)) => Ok(Fields { input, issues: vec![], at: vec!["body".into()] }),
            Ok(Value::Null) => fail(issue("missing", &["body"], "Field required", Value::Null)),
            Ok(other) => fail(issue(
                "model_attributes_type",
                &["body"],
                "Input should be a valid dictionary or object to extract fields from",
                other,
            )),
            Err(e) => fail(json!({"type": "json_invalid", "loc": ["body", e.column().saturating_sub(1)],
                "msg": "JSON decode error", "input": {}, "ctx": {"error": e.to_string()}})),
        }
    }

    pub fn nested(input: Obj) -> Fields {
        Fields { input, issues: vec![], at: vec![] }
    }

    fn fail(&mut self, kind: &str, key: &str, msg: &str) {
        let mut loc = self.at.clone();
        loc.push(key.into());
        let input = if kind == "missing" { Value::Object(self.input.clone()) } else { self.input[key].clone() };
        self.issues.push(json!({"type": kind, "loc": loc, "msg": msg, "input": input}));
    }

    /// Check the object at `key` (or at `key[index]`), adding its problems to these.
    pub fn within(&mut self, key: &str, index: Option<usize>, input: Obj, check: impl FnOnce(&mut Fields)) {
        let mut at = self.at.clone();
        at.push(key.into());
        at.extend(index.map(Value::from));
        let mut inner = Fields { input, issues: vec![], at };
        check(&mut inner);
        self.issues.append(&mut inner.issues);
    }

    /// The raw value; a missing one is an error.
    fn required(&mut self, key: &str) -> Option<Value> {
        let v = self.input.get(key).cloned();
        if v.is_none() {
            self.fail("missing", key, "Field required");
        }
        v
    }

    fn check<T>(&mut self, key: &str, v: Value, kind: &str, noun: &str, f: fn(Value) -> Option<T>) -> Option<T> {
        let out = f(v);
        if out.is_none() {
            self.fail(kind, key, &format!("Input should be a valid {noun}"));
        }
        out
    }

    pub fn str(&mut self, key: &str) -> String {
        self.required(key).and_then(|v| self.check(key, v, "string_type", "string", as_string)).unwrap_or_default()
    }
    pub fn str_or(&mut self, key: &str, default: &str) -> String {
        if self.input.contains_key(key) { self.str(key) } else { default.to_owned() }
    }
    /// `Optional[str] = None`, as JSON.
    pub fn opt_str(&mut self, key: &str) -> Value {
        self.optional(key, |f, k| f.str(k).into())
    }
    pub fn obj(&mut self, key: &str) -> Value {
        self.required(key)
            .and_then(|v| self.check(key, v, "dict_type", "dictionary", |v| v.is_object().then_some(v)))
            .unwrap_or_default()
    }
    pub fn opt_obj(&mut self, key: &str) -> Value {
        self.optional(key, |f, k| f.obj(k))
    }
    fn optional(&mut self, key: &str, read: fn(&mut Self, &str) -> Value) -> Value {
        match self.input.get(key) {
            None | Some(Value::Null) => Value::Null,
            Some(_) => read(self, key),
        }
    }
    /// `List[...]` whose items all satisfy `ok`.
    pub fn list(&mut self, key: &str, kind: &str, noun: &str, ok: fn(&Value) -> bool) -> Vec<Value> {
        let Some(v) = self.required(key) else { return vec![] };
        let Some(items) = self.check(key, v, "list_type", "list", |v| match v {
            Value::Array(a) => Some(a),
            _ => None,
        }) else {
            return vec![];
        };
        for (i, item) in items.iter().enumerate().filter(|(_, x)| !ok(x)) {
            let mut loc = self.at.clone();
            loc.extend([json!(key), json!(i)]);
            self.issues.push(json!({"type": kind, "loc": loc,
                "msg": format!("Input should be a valid {noun}"), "input": item}));
        }
        items
    }
    pub fn dicts(&mut self, key: &str) -> Vec<Value> {
        self.list(key, "dict_type", "dictionary", Value::is_object)
    }
    pub fn strings_or_empty(&mut self, key: &str) -> Vec<Value> {
        if self.has(key) { self.list(key, "string_type", "string", Value::is_string) } else { vec![] }
    }
    pub fn float(&mut self, key: &str) -> f64 {
        self.required(key).and_then(|v| self.check(key, v, "float_type", "number", as_float)).unwrap_or_default()
    }
    pub fn int_or(&mut self, key: &str, default: i64) -> i64 {
        let Some(v) = self.input.get(key).cloned() else { return default };
        self.check(key, v, "int_type", "integer", |v| {
            as_float(v).filter(|f| f.fract() == 0.0).map(|f| f as i64)
        })
        .unwrap_or_default()
    }
    pub fn bool(&mut self, key: &str) -> bool {
        self.required(key).and_then(|v| self.check(key, v, "bool_type", "boolean", as_bool)).unwrap_or_default()
    }
    pub fn has(&self, key: &str) -> bool {
        self.input.contains_key(key)
    }
    /// Is there a value other than null?
    pub fn has_value(&self, key: &str) -> bool {
        self.input.get(key).is_some_and(|v| !v.is_null())
    }

    pub fn finish(self) -> Result<(), ApiError> {
        if self.issues.is_empty() { Ok(()) } else { Err(ApiError::new(422, self.issues)) }
    }

    /// The problems as one readable string, or None: for manifests nested in a body.
    pub fn problems(self, model: &str) -> Option<String> {
        if self.issues.is_empty() {
            return None;
        }
        let n = self.issues.len();
        let mut text = format!("{n} validation error{} for {model}", if n == 1 { "" } else { "s" });
        for i in &self.issues {
            let loc: Vec<String> =
                i["loc"].as_array().into_iter().flatten().map(|l| l.to_string().replace('"', "")).collect();
            text += &format!("\n{}\n  {}", loc.join("."), i["msg"].as_str().unwrap_or_default());
        }
        Some(text)
    }
}

fn as_string(v: Value) -> Option<String> {
    match v {
        Value::String(s) => Some(s),
        _ => None,
    }
}

fn as_float(v: Value) -> Option<f64> {
    match v {
        Value::Number(n) => n.as_f64(),
        Value::String(s) => s.trim().parse().ok(),
        Value::Bool(b) => Some(b.into()),
        _ => None,
    }
}

fn as_bool(v: Value) -> Option<bool> {
    match v {
        Value::Bool(b) => Some(b),
        Value::Number(n) if n.as_f64() == Some(1.0) => Some(true),
        Value::Number(n) if n.as_f64() == Some(0.0) => Some(false),
        Value::String(s) => match s.to_lowercase().as_str() {
            "true" | "1" | "yes" | "on" | "y" | "t" => Some(true),
            "false" | "0" | "no" | "off" | "n" | "f" => Some(false),
            _ => None,
        },
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn fields(s: &'static str) -> Fields {
        Fields::body(&Bytes::from_static(s.as_bytes())).unwrap()
    }

    #[test]
    fn problems_are_reported_the_way_fastapi_does() {
        let mut f = fields(r#"{"user_id":"u"}"#);
        assert_eq!((f.str("user_id"), f.str("service_id")), ("u".into(), String::new()));
        assert_eq!(
            f.finish().unwrap_err().1,
            json!([{"type": "missing", "loc": ["body", "service_id"], "msg": "Field required",
                    "input": {"user_id": "u"}}])
        );
        let e = Fields::body(&Bytes::new()).err().unwrap();
        assert_eq!(e.1[0]["loc"], json!(["body"]));
    }

    #[test]
    fn values_are_coerced_like_pydantic() {
        let mut f = fields(r#"{"g":"12.5","n":3.0,"b":"yes","s":5,"l":[{},1],"o":null}"#);
        assert_eq!((f.float("g"), f.int_or("n", 1), f.int_or("zz", 9), f.bool("b")), (12.5, 3, 9, true));
        assert!(f.opt_obj("o").is_null());
        f.str("s");
        f.dicts("l");
        let issues = f.finish().unwrap_err().1;
        assert_eq!(issues[0]["type"], "string_type");
        assert_eq!(issues[1]["loc"], json!(["body", "l", 1]));
    }
}
