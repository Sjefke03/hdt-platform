//! `when:` conditions of HDT-CWL workflow steps.
//!
//! Conditions are written in Python syntax and used to go through Python's `eval`. This is an
//! interpreter for the part of that syntax conditions use: `and`/`or`/`not` (lazy), chained
//! comparisons, `in`, `is`, arithmetic, attribute and `[]` access, list literals, and the
//! functions abs, min, max, len, round. Anything else is an error that names the problem, and
//! an error fails the workflow it occurs in, not the orchestrator.
//!
//! `inputs.<name>` and `steps.<step>.<output>` are null when absent, so optional inputs can be
//! tested; `steps.<step>` for a step that has not run is an error.

use std::borrow::Cow;
use std::cmp::Ordering;

use hdt_shared::json::{truthy, Obj};
use serde_json::{json, Value};

type R<T> = Result<T, String>;

/// Evaluate a condition; an empty one is true.
pub fn eval(expr: &str, inputs: &Obj, steps: &Obj) -> R<bool> {
    if expr.trim().is_empty() {
        return Ok(true);
    }
    let run = || {
        let mut p = Parser { tokens: tokenize(expr)?, at: 0 };
        let tree = p.or()?;
        if p.at < p.tokens.len() {
            return Err(format!("unexpected {}", p.tokens[p.at].text()));
        }
        let scope = Scope { inputs, steps };
        Ok(truthy(&*scope.value(&tree)?))
    };
    run().map_err(|e| format!("condition `{expr}`: {e}"))
}

#[derive(Debug, Clone, PartialEq)]
enum Token {
    Name(String),
    Literal(Value),
    Op(&'static str),
}

impl Token {
    fn text(&self) -> String {
        match self {
            Token::Name(n) => format!("'{n}'"),
            Token::Literal(v) => v.to_string(),
            Token::Op(o) => format!("'{o}'"),
        }
    }
}

/// Longest first, so `<=` is not read as `<` and `=`.
const OPS: [&str; 20] = [
    "**", "//", "<=", ">=", "==", "!=", "<", ">", "+", "-", "*", "/", "%", "(", ")", "[", "]", ",", ".", "=",
];

fn tokenize(src: &str) -> R<Vec<Token>> {
    let mut out = Vec::new();
    let mut rest = src.trim_start();
    while let Some(c) = rest.chars().next() {
        let next_is_digit = rest[c.len_utf8()..].starts_with(|d: char| d.is_ascii_digit());
        let len = if c.is_ascii_digit() || (c == '.' && next_is_digit) {
            let len = number_len(rest);
            out.push(Token::Literal(number(&rest[..len])?));
            len
        } else if c == '_' || c.is_alphabetic() {
            let len = rest.find(|c: char| c != '_' && !c.is_alphanumeric()).unwrap_or(rest.len());
            out.push(match &rest[..len] {
                "None" | "null" => Token::Literal(Value::Null),
                "True" => Token::Literal(true.into()),
                "False" => Token::Literal(false.into()),
                name => Token::Name(name.to_owned()),
            });
            len
        } else if c == '\'' || c == '"' {
            let (text, len) = string(rest, c)?;
            out.push(Token::Literal(text.into()));
            len
        } else {
            let op = OPS.iter().find(|op| rest.starts_with(**op)).ok_or(format!("unexpected character '{c}'"))?;
            out.push(Token::Op(op));
            op.len()
        };
        rest = rest[len..].trim_start();
    }
    Ok(out)
}

fn number_len(s: &str) -> usize {
    let b = s.as_bytes();
    let mut i = 0;
    while i < b.len() {
        let exponent_sign = matches!(b[i], b'+' | b'-') && matches!(b[i - 1], b'e' | b'E');
        if !(b[i].is_ascii_digit() || matches!(b[i], b'.' | b'e' | b'E' | b'_') || exponent_sign) {
            break;
        }
        i += 1;
    }
    i
}

fn number(s: &str) -> R<Value> {
    let s = s.replace('_', "");
    if let Ok(i) = s.parse::<i64>() {
        return Ok(i.into());
    }
    s.parse::<f64>().map(|f| json!(f)).map_err(|_| format!("invalid number '{s}'"))
}

/// A quoted string and its length in the source.
fn string(s: &str, quote: char) -> R<(String, usize)> {
    let mut text = String::new();
    let mut chars = s.char_indices().skip(1);
    while let Some((i, c)) = chars.next() {
        match c {
            _ if c == quote => return Ok((text, i + 1)),
            '\\' => match chars.next() {
                Some((_, 'n')) => text.push('\n'),
                Some((_, 't')) => text.push('\t'),
                Some((_, e @ ('\\' | '\'' | '"'))) => text.push(e),
                _ => return Err("unsupported escape in string".into()),
            },
            _ => text.push(c),
        }
    }
    Err("unterminated string".into())
}

#[derive(Debug)]
enum Expr {
    Literal(Value),
    Name(String),
    List(Vec<Expr>),
    Attr(Box<Expr>, String),
    Index(Box<Expr>, Box<Expr>),
    Call(Box<Expr>, Vec<Expr>),
    Not(Box<Expr>),
    Neg(Box<Expr>),
    And(Box<Expr>, Box<Expr>),
    Or(Box<Expr>, Box<Expr>),
    Compare(Box<Expr>, Vec<(&'static str, Expr)>),
    Math(&'static str, Box<Expr>, Box<Expr>),
}

struct Parser {
    tokens: Vec<Token>,
    at: usize,
}

impl Parser {
    fn op(&mut self, ops: &[&'static str]) -> Option<&'static str> {
        let Some(Token::Op(o)) = self.tokens.get(self.at) else { return None };
        let found = ops.iter().find(|x| *x == o)?;
        self.at += 1;
        Some(found)
    }
    fn word(&mut self, w: &str) -> bool {
        let hit = matches!(self.tokens.get(self.at), Some(Token::Name(n)) if n == w);
        self.at += usize::from(hit);
        hit
    }
    fn expect(&mut self, op: &'static str) -> R<()> {
        self.op(&[op]).map(|_| ()).ok_or_else(|| format!("expected '{op}'"))
    }

    fn or(&mut self) -> R<Expr> {
        let mut left = self.and()?;
        while self.word("or") {
            left = Expr::Or(left.into(), self.and()?.into());
        }
        Ok(left)
    }
    fn and(&mut self) -> R<Expr> {
        let mut left = self.not()?;
        while self.word("and") {
            left = Expr::And(left.into(), self.not()?.into());
        }
        Ok(left)
    }
    fn not(&mut self) -> R<Expr> {
        if self.word("not") { Ok(Expr::Not(self.not()?.into())) } else { self.comparison() }
    }
    fn comparison(&mut self) -> R<Expr> {
        let first = self.sum()?;
        let mut rest = Vec::new();
        loop {
            let op = if let Some(op) = self.op(&["<=", ">=", "==", "!=", "<", ">"]) {
                op
            } else if self.word("in") {
                "in"
            } else if self.word("is") {
                if self.word("not") { "is not" } else { "is" }
            } else if self.word("not") {
                if !self.word("in") {
                    return Err("expected 'in' after 'not'".into());
                }
                "not in"
            } else {
                break;
            };
            rest.push((op, self.sum()?));
        }
        Ok(if rest.is_empty() { first } else { Expr::Compare(first.into(), rest) })
    }
    fn sum(&mut self) -> R<Expr> {
        let mut left = self.product()?;
        while let Some(op) = self.op(&["+", "-"]) {
            left = Expr::Math(op, left.into(), self.product()?.into());
        }
        Ok(left)
    }
    fn product(&mut self) -> R<Expr> {
        let mut left = self.unary()?;
        while let Some(op) = self.op(&["//", "*", "/", "%"]) {
            left = Expr::Math(op, left.into(), self.unary()?.into());
        }
        Ok(left)
    }
    fn unary(&mut self) -> R<Expr> {
        if self.op(&["-"]).is_some() {
            return Ok(Expr::Neg(self.unary()?.into()));
        }
        if self.op(&["+"]).is_some() {
            return self.unary();
        }
        let base = self.postfix()?;
        // `**` binds tighter than a minus on its left and is right-associative.
        if self.op(&["**"]).is_some() {
            return Ok(Expr::Math("**", base.into(), self.unary()?.into()));
        }
        Ok(base)
    }
    fn postfix(&mut self) -> R<Expr> {
        let mut e = self.atom()?;
        loop {
            if self.op(&["."]).is_some() {
                let Some(Token::Name(n)) = self.tokens.get(self.at).cloned() else {
                    return Err("expected a name after '.'".into());
                };
                self.at += 1;
                e = Expr::Attr(e.into(), n);
            } else if self.op(&["["]).is_some() {
                let i = self.or()?;
                self.expect("]")?;
                e = Expr::Index(e.into(), i.into());
            } else if self.op(&["("]).is_some() {
                e = Expr::Call(e.into(), self.items(")")?);
            } else {
                return Ok(e);
            }
        }
    }
    fn atom(&mut self) -> R<Expr> {
        if self.op(&["("]).is_some() {
            let first = self.or()?;
            if self.op(&[","]).is_none() {
                self.expect(")")?;
                return Ok(first);
            }
            let mut items = vec![first];
            items.extend(self.items(")")?);
            return Ok(Expr::List(items));
        }
        if self.op(&["["]).is_some() {
            return Ok(Expr::List(self.items("]")?));
        }
        let t = self.tokens.get(self.at).cloned().ok_or("unexpected end")?;
        self.at += 1;
        match t {
            Token::Literal(v) => Ok(Expr::Literal(v)),
            Token::Name(n) => Ok(Expr::Name(n)),
            Token::Op(_) => Err(format!("unexpected {}", t.text())),
        }
    }
    /// Comma-separated expressions up to `close`.
    fn items(&mut self, close: &'static str) -> R<Vec<Expr>> {
        let mut out = Vec::new();
        while self.op(&[close]).is_none() {
            out.push(self.or()?);
            if self.op(&[","]).is_none() {
                self.expect(close)?;
                break;
            }
        }
        Ok(out)
    }
}

struct Scope<'a> {
    inputs: &'a Obj,
    steps: &'a Obj,
}

type V<'a> = Cow<'a, Value>;

impl<'a> Scope<'a> {
    fn value(&self, e: &Expr) -> R<V<'a>> {
        let own = |v: Value| Ok(Cow::Owned(v));
        match e {
            Expr::Literal(v) => own(v.clone()),
            Expr::Name(n) => Err(match n.as_str() {
                "inputs" | "steps" => format!("'{n}' needs a field, such as {n}.x"),
                _ => format!("name '{n}' is not defined"),
            }),
            Expr::List(items) => {
                own(items.iter().map(|i| Ok(self.value(i)?.into_owned())).collect::<R<Vec<_>>>()?.into())
            }
            Expr::Attr(base, name) => self.attr(base, name),
            Expr::Index(base, i) => {
                let (base, i) = (self.value(base)?, self.value(i)?);
                own(index(&base, &i).cloned().ok_or_else(|| format!("no element {i} in {}", kind(&base)))?)
            }
            Expr::Call(f, args) => own(self.call(f, args)?),
            Expr::Not(x) => own((!truthy(&*self.value(x)?)).into()),
            Expr::Neg(x) => own(math("-", &json!(0), &*self.value(x)?)?),
            Expr::And(a, b) => {
                let a = self.value(a)?;
                if truthy(&a) { self.value(b) } else { Ok(a) }
            }
            Expr::Or(a, b) => {
                let a = self.value(a)?;
                if truthy(&a) { Ok(a) } else { self.value(b) }
            }
            Expr::Compare(first, rest) => {
                let mut left = self.value(first)?;
                for (op, right) in rest {
                    let right = self.value(right)?;
                    if !compare(op, &left, &right)? {
                        return own(false.into());
                    }
                    left = right;
                }
                own(true.into())
            }
            Expr::Math(op, a, b) => own(math(op, &*self.value(a)?, &*self.value(b)?)?),
        }
    }

    fn attr(&self, base: &Expr, name: &str) -> R<V<'a>> {
        let missing = || Ok(Cow::Owned(Value::Null));
        match base {
            Expr::Name(n) if n == "inputs" => self.inputs.get(name).map_or_else(missing, |v| Ok(Cow::Borrowed(v))),
            Expr::Name(n) if n == "steps" => Err(format!("'steps.{name}' needs an output name")),
            Expr::Attr(root, step) if matches!(&**root, Expr::Name(n) if n == "steps") => {
                let outputs = self.steps.get(step).ok_or_else(|| format!("step '{step}' has not run"))?;
                outputs.get(name).map_or_else(missing, |v| Ok(Cow::Borrowed(v)))
            }
            _ => Err(format!("{} has no attribute '{name}'", kind(&*self.value(base)?))),
        }
    }

    fn call(&self, f: &Expr, args: &[Expr]) -> R<Value> {
        let args = args.iter().map(|a| self.value(a)).collect::<R<Vec<_>>>()?;
        // The one method: dict.get(key[, default])
        if let Expr::Attr(base, method) = f {
            let base = self.value(base)?;
            let (Value::Object(o), "get", Some(key)) = (&*base, method.as_str(), args.first()) else {
                return Err(format!("{} has no method '{method}'", kind(&base)));
            };
            let found = key.as_str().and_then(|k| o.get(k)).cloned();
            return Ok(found.unwrap_or_else(|| args.get(1).map(|d| (**d).clone()).unwrap_or_default()));
        }
        let Expr::Name(name) = f else { return Err("only functions can be called".into()) };
        let one = || args.first().map(|a| &**a).ok_or(format!("{name}() needs an argument"));
        match name.as_str() {
            "abs" => match one()? {
                v if compare("<", v, &json!(0))? => math("-", &json!(0), v),
                v => math("+", v, &json!(0)),
            },
            "len" => match one()? {
                Value::String(s) => Ok(s.chars().count().into()),
                Value::Array(a) => Ok(a.len().into()),
                Value::Object(o) => Ok(o.len().into()),
                v => Err(format!("{} has no len()", kind(v))),
            },
            "round" => {
                let x = float(one()?)?;
                match args.get(1) {
                    Some(d) => {
                        let digits = d.as_u64().ok_or("round() needs a whole number of digits")?;
                        Ok(json!(hdt_shared::json::round(x, digits as usize)))
                    }
                    None => Ok((x.round_ties_even() as i64).into()),
                }
            }
            "min" | "max" => {
                let list: Vec<&Value> = match (args.len(), one()?) {
                    (1, Value::Array(a)) => a.iter().collect(),
                    _ => args.iter().map(|a| &**a).collect(),
                };
                let mut best = *list.first().ok_or(format!("{name}() of an empty list"))?;
                for v in &list[1..] {
                    if compare(if name == "min" { "<" } else { ">" }, v, best)? {
                        best = v;
                    }
                }
                Ok(best.clone())
            }
            _ => Err(format!("function '{name}' is not available")),
        }
    }
}

fn kind(v: &Value) -> &'static str {
    match v {
        Value::Null => "null",
        Value::Bool(_) => "a boolean",
        Value::Number(_) => "a number",
        Value::String(_) => "a string",
        Value::Array(_) => "a list",
        Value::Object(_) => "an object",
    }
}

/// Numbers, with True and False counting as 1 and 0.
fn as_number(v: &Value) -> Option<f64> {
    v.as_f64().or_else(|| v.as_bool().map(f64::from))
}

fn float(v: &Value) -> R<f64> {
    as_number(v).ok_or_else(|| format!("expected a number, got {}", kind(v)))
}

fn as_int(v: &Value) -> Option<i64> {
    v.as_i64().or_else(|| v.as_bool().map(i64::from))
}

fn equal(a: &Value, b: &Value) -> bool {
    match (a, b) {
        (Value::Array(x), Value::Array(y)) => x.len() == y.len() && x.iter().zip(y).all(|(x, y)| equal(x, y)),
        (Value::Object(x), Value::Object(y)) => {
            x.len() == y.len() && x.iter().all(|(k, v)| y.get(k).is_some_and(|w| equal(v, w)))
        }
        _ => match (as_number(a), as_number(b)) {
            (Some(x), Some(y)) => x == y,
            _ => a == b,
        },
    }
}

fn index<'v>(base: &'v Value, i: &Value) -> Option<&'v Value> {
    match base {
        Value::Object(o) => o.get(i.as_str()?),
        Value::Array(a) => {
            let i = as_int(i)?;
            a.get(if i < 0 { a.len().checked_sub(i.unsigned_abs() as usize)? } else { i as usize })
        }
        _ => None,
    }
}

fn compare(op: &str, a: &Value, b: &Value) -> R<bool> {
    let contains = || match b {
        Value::Object(o) => Ok(a.as_str().is_some_and(|k| o.contains_key(k))),
        Value::Array(l) => Ok(l.iter().any(|x| equal(a, x))),
        Value::String(s) => a.as_str().map(|x| s.contains(x)).ok_or(format!("cannot look for {} in a string", kind(a))),
        _ => Err(format!("cannot look inside {}", kind(b))),
    };
    let order = || match (a, b) {
        (Value::String(x), Value::String(y)) => Ok(x.cmp(y)),
        _ => match (as_number(a), as_number(b)) {
            (Some(x), Some(y)) => x.partial_cmp(&y).ok_or("not comparable".to_owned()),
            _ => Err(format!("'{op}' is not supported between {} and {}", kind(a), kind(b))),
        },
    };
    Ok(match op {
        "==" => equal(a, b),
        "!=" => !equal(a, b),
        "is" => a == b,
        "is not" => a != b,
        "in" => contains()?,
        "not in" => !contains()?,
        "<" => order()? == Ordering::Less,
        "<=" => order()? != Ordering::Greater,
        ">" => order()? == Ordering::Greater,
        _ => order()? != Ordering::Less,
    })
}

fn math(op: &str, a: &Value, b: &Value) -> R<Value> {
    if let (Some(x), Some(y)) = (as_int(a), as_int(b)) {
        let whole = match op {
            "+" => x.checked_add(y),
            "-" => x.checked_sub(y),
            "*" => x.checked_mul(y),
            "**" => u32::try_from(y).ok().and_then(|y| x.checked_pow(y)),
            "//" | "%" if y == 0 => return Err("division by zero".into()),
            // Python floors where Rust truncates.
            "//" => x.checked_div(y).map(|q| if x % y != 0 && (x < 0) != (y < 0) { q - 1 } else { q }),
            "%" => x.checked_rem(y).map(|r| if r != 0 && (r < 0) != (y < 0) { r + y } else { r }),
            _ => None,
        };
        if let Some(n) = whole {
            return Ok(n.into());
        }
    }
    let (x, y) = (float(a)?, float(b)?);
    if y == 0.0 && matches!(op, "/" | "//" | "%") {
        return Err("division by zero".into());
    }
    let out = match op {
        "+" => x + y,
        "-" => x - y,
        "*" => x * y,
        "/" => x / y,
        "//" => (x / y).floor(),
        "%" => x - y * (x / y).floor(),
        _ => x.powf(y),
    };
    if out.is_finite() { Ok(json!(out)) } else { Err("result is not a finite number".into()) }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn check(expr: &str) -> R<bool> {
        let inputs = json!({"weight": 82, "panel": {"timestamps_min": [0, 30]}, "zero": 0, "w": {"value": 82},
            "name": "ab", "list": [1, 2, 3], "none": null});
        let steps = json!({"calibrate": {"params": {"k1": 0.5}}, "skipped": {}});
        eval(expr, inputs.as_object().unwrap(), steps.as_object().unwrap())
    }

    /// Every expression here gives the same answer under Python's eval with the old namespace
    /// (`inputs`/`steps` objects, null = None).
    #[test]
    fn same_answers_as_python() {
        for (expr, want) in [
            ("", true),
            // the conditions the shipped workflows use
            ("inputs.weight < 75", false),
            ("inputs.weight >= 75", true),
            ("inputs.dose != null", false),
            ("inputs.dose == null", true),
            ("inputs.panel != null and 'timestamps_min' in inputs.panel", true),
            ("inputs.dose != null and 'timestamps_min' in inputs.dose", false),
            ("inputs.panel != null and (inputs.x != null or steps.calibrate.params != null)", true),
            // the rest of the language
            ("steps.skipped.anything is None", true),
            ("not inputs.zero", true),
            ("inputs.zero is not None", true),
            ("inputs.none", false),
            ("0 < inputs.weight <= 82 < 100", true),
            ("1 < 3 > 2 != 2", false),
            ("inputs.weight / 2 == 41", true),
            ("-7 // 2 == -4 and -7 % 3 == 2 and 7 % -3 == -2", true),
            ("2 ** 3 ** 2 == 512 and -2 ** 2 == -4", true),
            ("1 + 2 * 3 - 4 == 3", true),
            ("abs(-2.5) == 2.5 and max(1, 5, 3) == 5 and min([4, 2]) == 2", true),
            ("len(inputs.list) == 3 and len('héé') == 3", true),
            ("round(2.5) == 2 and round(2.675, 2) == 2.67", true),
            ("inputs.name in ['ab', \"cd\"]", true),
            ("inputs.name not in ('x', 'y')", true),
            ("'a' in inputs.name and 'z' not in inputs.name", true),
            ("inputs.list[0] == 1 and inputs.list[-1] == 3", true),
            ("inputs.w['value'] > 80 and inputs.w.get('value') > 80 and inputs.w.get('q', 1) == 1", true),
            ("True == 1 and 1.0 == 1", true),
            ("inputs.list == [1, 2.0, 3]", true),
            ("null or inputs.weight", true),
            ("1e2 == 100 and .5 < 1", true),
            // `or` stops at the first true side, so the bad right side is never evaluated
            ("True or inputs.w > 1", true),
        ] {
            assert_eq!(check(expr), Ok(want), "{expr}");
        }
    }

    #[test]
    fn errors_are_reported_not_fatal() {
        for (expr, why) in [
            ("inputs.w >= 75", "'>=' is not supported between an object and a number"),
            ("inputs.dose > 1", "'>' is not supported between null and a number"),
            ("steps.later.x != null", "step 'later' has not run"),
            ("inputs.w.value > 1", "an object has no attribute 'value'"),
            ("weight > 1", "name 'weight' is not defined"),
            ("inputs.weight >", "unexpected end"),
            ("inputs.weight 5", "unexpected 5"),
            ("open('x')", "function 'open' is not available"),
            ("1 / 0", "division by zero"),
            ("lambda: 1", "unexpected character ':'"),
            ("'abc", "unterminated string"),
        ] {
            assert_eq!(check(expr), Err(format!("condition `{expr}`: {why}")));
        }
    }
}
