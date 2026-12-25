//! Reading loosely typed payloads. These follow Python truthiness, because the callers port
//! code written as `payload.get("x") or default`.

use serde_json::{Map, Value};

pub type Obj = Map<String, Value>;

pub trait Get {
    fn get_val(&self, key: &str) -> Option<&Value>;

    /// `d.get(key)`, with JSON null read as absent.
    fn val(&self, key: &str) -> Option<&Value> {
        self.get_val(key).filter(|v| !v.is_null())
    }
    /// A non-empty string.
    fn text(&self, key: &str) -> Option<&str> {
        self.val(key).and_then(Value::as_str).filter(|s| !s.is_empty())
    }
    fn obj(&self, key: &str) -> Option<&Obj> {
        self.val(key).and_then(Value::as_object)
    }
    fn arr(&self, key: &str) -> &[Value] {
        self.val(key).and_then(Value::as_array).map_or(&[], Vec::as_slice)
    }
    fn num(&self, key: &str) -> Option<f64> {
        self.val(key).and_then(Value::as_f64)
    }
    fn truthy(&self, key: &str) -> bool {
        self.get_val(key).is_some_and(truthy)
    }
}

impl Get for Obj {
    fn get_val(&self, key: &str) -> Option<&Value> {
        self.get(key)
    }
}

impl Get for Value {
    fn get_val(&self, key: &str) -> Option<&Value> {
        self.as_object()?.get(key)
    }
}

pub fn truthy(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64() != Some(0.0),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

/// Round to `digits` decimals exactly as Python's `round(x, n)` does: on the shortest-error
/// decimal expansion of the double, ties to even. Rust's formatter does the same.
pub fn round(x: f64, digits: usize) -> f64 {
    if x.is_finite() { format!("{x:.digits$}").parse().unwrap_or(x) } else { x }
}

/// A field the request cannot do without. The error text is that of Python's KeyError,
/// which is what clients have been getting.
pub fn need<'a>(o: &'a Obj, key: &str) -> anyhow::Result<&'a str> {
    match o.get(key) {
        Some(Value::String(s)) => Ok(s),
        Some(_) => anyhow::bail!("'{key}' must be a string"),
        None => anyhow::bail!("'{key}'"),
    }
}
