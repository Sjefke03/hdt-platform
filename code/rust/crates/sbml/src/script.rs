//! The little expression language a manifest's `derived` formulas and scalar outputs are
//! written in (`documentation/v4/executable-formats.md` §3.4).
//!
//! It is arithmetic and comparisons over named numbers plus calls to a fixed table of helpers,
//! and nothing else (a comparison is 1 or 0): there is no name lookup to escape through, no attribute access, no indexing. The
//! Python runner reaches that by walking an AST and refusing every node kind it does not
//! admit; here the grammar simply has nothing else in it.

use std::collections::HashMap;

use anyhow::{bail, Context, Result};

/// A parsed expression. `Call` keeps its helper's name: which helper is which is the
/// evaluator's business, and the selection a call reads has to be known before the run.
#[derive(Clone, Debug)]
pub enum Node {
    Number(f64),
    Text(String),
    Name(String),
    Neg(Box<Node>),
    Binary(char, Box<Node>, Box<Node>),
    /// `a // b` and `a ** b`, kept apart from the single-character operators.
    FloorDiv(Box<Node>, Box<Node>),
    Power(Box<Node>, Box<Node>),
    /// `<`, `<=`, `>`, `>=`, `and`, `or`: 1 when it holds, 0 when it does not.
    Test(String, Box<Node>, Box<Node>),
    Call(String, Vec<Node>),
}

#[derive(Debug, PartialEq)]
enum Token {
    Number(f64),
    Text(String),
    Name(String),
    Op(String),
}

fn tokenize(src: &str) -> Result<Vec<Token>> {
    let chars: Vec<char> = src.chars().collect();
    let mut out = Vec::new();
    let mut i = 0;
    while i < chars.len() {
        let c = chars[i];
        if c.is_whitespace() {
            i += 1;
        } else if c.is_ascii_digit() || (c == '.' && chars.get(i + 1).is_some_and(char::is_ascii_digit))
        {
            let start = i;
            while i < chars.len()
                && (chars[i].is_ascii_digit()
                    || chars[i] == '.'
                    || chars[i] == 'e'
                    || chars[i] == 'E'
                    || ((chars[i] == '+' || chars[i] == '-')
                        && matches!(chars[i - 1], 'e' | 'E')))
            {
                i += 1;
            }
            let text: String = chars[start..i].iter().collect();
            out.push(Token::Number(
                text.parse().with_context(|| format!("'{text}' is not a number"))?,
            ));
        } else if c.is_alphabetic() || c == '_' {
            let start = i;
            while i < chars.len() && (chars[i].is_alphanumeric() || chars[i] == '_' || chars[i] == '.')
            {
                i += 1;
            }
            out.push(Token::Name(chars[start..i].iter().collect()));
        } else if c == '\'' || c == '"' {
            let mut text = String::new();
            i += 1;
            while i < chars.len() && chars[i] != c {
                text.push(chars[i]);
                i += 1;
            }
            if i >= chars.len() {
                bail!("a string in the expression is never closed");
            }
            i += 1;
            out.push(Token::Text(text));
        } else if "+-*/%(),<>".contains(c) {
            // These are two characters; everything else here is one.
            let two: String = chars[i..(i + 2).min(chars.len())].iter().collect();
            if ["**", "//", "<=", ">="].contains(&two.as_str()) {
                out.push(Token::Op(two));
                i += 2;
            } else {
                out.push(Token::Op(c.to_string()));
                i += 1;
            }
        } else {
            bail!("'{c}' is not allowed in an expression");
        }
    }
    Ok(out)
}

struct Parser {
    tokens: Vec<Token>,
    at: usize,
}

impl Parser {
    fn peek(&self) -> Option<&Token> {
        self.tokens.get(self.at)
    }

    fn eat_op(&mut self, op: &str) -> bool {
        if matches!(self.peek(), Some(Token::Op(o)) if o == op) {
            self.at += 1;
            return true;
        }
        false
    }

    fn eat_word(&mut self, word: &str) -> bool {
        let found = matches!(self.peek(), Some(Token::Name(n)) if n == word);
        self.at += usize::from(found);
        found
    }

    /// `or` binds loosest, then `and`, then a comparison, as in Python.
    fn expression(&mut self) -> Result<Node> {
        let mut left = self.conjunction()?;
        while self.eat_word("or") {
            left = Node::Test("or".into(), Box::new(left), Box::new(self.conjunction()?));
        }
        Ok(left)
    }

    fn conjunction(&mut self) -> Result<Node> {
        let mut left = self.comparison()?;
        while self.eat_word("and") {
            left = Node::Test("and".into(), Box::new(left), Box::new(self.comparison()?));
        }
        Ok(left)
    }

    /// One comparison. `a < b < c` means something else in every language, so it is left
    /// over for the caller to refuse.
    fn comparison(&mut self) -> Result<Node> {
        let left = self.sum()?;
        for op in ["<=", ">=", "<", ">"] {
            if self.eat_op(op) {
                return Ok(Node::Test(op.into(), Box::new(left), Box::new(self.sum()?)));
            }
        }
        Ok(left)
    }

    /// Sums and differences.
    fn sum(&mut self) -> Result<Node> {
        let mut left = self.term()?;
        loop {
            if self.eat_op("+") {
                left = Node::Binary('+', Box::new(left), Box::new(self.term()?));
            } else if self.eat_op("-") {
                left = Node::Binary('-', Box::new(left), Box::new(self.term()?));
            } else {
                return Ok(left);
            }
        }
    }

    fn term(&mut self) -> Result<Node> {
        let mut left = self.unary()?;
        loop {
            left = if self.eat_op("*") {
                Node::Binary('*', Box::new(left), Box::new(self.unary()?))
            } else if self.eat_op("//") {
                Node::FloorDiv(Box::new(left), Box::new(self.unary()?))
            } else if self.eat_op("/") {
                Node::Binary('/', Box::new(left), Box::new(self.unary()?))
            } else if self.eat_op("%") {
                Node::Binary('%', Box::new(left), Box::new(self.unary()?))
            } else {
                return Ok(left);
            };
        }
    }

    fn unary(&mut self) -> Result<Node> {
        if self.eat_op("-") {
            return Ok(Node::Neg(Box::new(self.unary()?)));
        }
        if self.eat_op("+") {
            return self.unary();
        }
        self.power()
    }

    /// `**` binds tighter than a unary minus on its left and groups to the right, as in Python.
    fn power(&mut self) -> Result<Node> {
        let base = self.atom()?;
        if self.eat_op("**") {
            return Ok(Node::Power(Box::new(base), Box::new(self.unary()?)));
        }
        Ok(base)
    }

    fn atom(&mut self) -> Result<Node> {
        match self.tokens.get(self.at) {
            Some(Token::Number(v)) => {
                let v = *v;
                self.at += 1;
                Ok(Node::Number(v))
            }
            Some(Token::Text(t)) => {
                let t = t.clone();
                self.at += 1;
                Ok(Node::Text(t))
            }
            Some(Token::Name(name)) => {
                let name = name.clone();
                self.at += 1;
                if !self.eat_op("(") {
                    return Ok(Node::Name(name));
                }
                let mut args = Vec::new();
                if !self.eat_op(")") {
                    loop {
                        args.push(self.expression()?);
                        if self.eat_op(")") {
                            break;
                        }
                        if !self.eat_op(",") {
                            bail!("expected ',' or ')' in the arguments of '{name}'");
                        }
                    }
                }
                Ok(Node::Call(name, args))
            }
            Some(Token::Op(op)) if op == "(" => {
                self.at += 1;
                let inner = self.expression()?;
                if !self.eat_op(")") {
                    bail!("a '(' in the expression is never closed");
                }
                Ok(inner)
            }
            other => bail!("unexpected {} in the expression", describe(other)),
        }
    }
}

fn describe(token: Option<&Token>) -> String {
    match token {
        None => "end of the expression".to_owned(),
        Some(Token::Op(o)) => format!("'{o}'"),
        Some(Token::Number(n)) => format!("{n}"),
        Some(Token::Name(n)) => format!("'{n}'"),
        Some(Token::Text(t)) => format!("'{t}'"),
    }
}

pub fn parse(src: &str) -> Result<Node> {
    if src.trim().is_empty() {
        bail!("the expression is empty");
    }
    if src.len() > 2000 {
        bail!("the expression is longer than 2000 characters");
    }
    let mut parser = Parser { tokens: tokenize(src)?, at: 0 };
    let node = parser.expression()?;
    if parser.at != parser.tokens.len() {
        bail!("the expression has trailing {}", describe(parser.peek()));
    }
    Ok(node)
}

/// What a helper call can be given and what it answers.
pub trait Helpers {
    /// `name` is the helper, `args` its arguments: a string argument is a model selection.
    fn call(&self, name: &str, args: &[Value]) -> Result<f64>;
}

#[derive(Clone, Debug)]
pub enum Value {
    Number(f64),
    Text(String),
}

impl Value {
    pub fn number(&self, what: &str) -> Result<f64> {
        match self {
            Value::Number(v) => Ok(*v),
            Value::Text(t) => bail!("{what} expected a number, got the text '{t}'"),
        }
    }

    pub fn text(&self, what: &str) -> Result<&str> {
        match self {
            Value::Text(t) => Ok(t),
            Value::Number(v) => bail!("{what} expected a selection, got the number {v}"),
        }
    }
}

/// The helpers that need no time course, so a `derived` formula can use them too.
pub fn scalar_helper(name: &str, args: &[Value]) -> Option<Result<f64>> {
    let one = |what: &str| args[0].number(what);
    Some(match name {
        "log" | "log10" if args.len() == 1 => one(name).and_then(|x| {
            if x <= 0.0 {
                // A concentration is zero at t = 0 and can be zero at the end of a long
                // window; -inf would travel into an output as if it were a number.
                bail!(
                    "{name}({x}) is undefined — the argument of a logarithm must be \
                     strictly positive"
                )
            } else {
                Ok(if name == "log" { x.ln() } else { x.log10() })
            }
        }),
        "exp" if args.len() == 1 => one(name).map(f64::exp),
        "sqrt" if args.len() == 1 => one(name).map(f64::sqrt),
        "abs" if args.len() == 1 => one(name).map(f64::abs),
        "round" if args.len() == 1 => one(name).map(|x| {
            // Python rounds halves to even, and a manifest's numbers are read by people.
            let r = x.round();
            if (x - x.trunc()).abs() == 0.5 && r % 2.0 != 0.0 {
                r - x.signum()
            } else {
                r
            }
        }),
        "min" if !args.is_empty() => args
            .iter()
            .map(|a| a.number("min"))
            .try_fold(f64::INFINITY, |m, v| v.map(|v| m.min(v))),
        "max" if !args.is_empty() => args
            .iter()
            .map(|a| a.number("max"))
            .try_fold(f64::NEG_INFINITY, |m, v| v.map(|v| m.max(v))),
        _ => return None,
    })
}

/// Evaluate over `names` and a helper table.
pub fn eval(node: &Node, names: &HashMap<String, f64>, helpers: &dyn Helpers) -> Result<f64> {
    Ok(match value_of(node, names, helpers)? {
        Value::Number(v) => v,
        Value::Text(t) => bail!("the expression is the text '{t}', not a number"),
    })
}

fn value_of(node: &Node, names: &HashMap<String, f64>, helpers: &dyn Helpers) -> Result<Value> {
    let number = |n: &Node| -> Result<f64> {
        match value_of(n, names, helpers)? {
            Value::Number(v) => Ok(v),
            Value::Text(t) => bail!("'{t}' is text, and arithmetic needs a number"),
        }
    };
    Ok(match node {
        Node::Number(v) => Value::Number(*v),
        Node::Text(t) => Value::Text(t.clone()),
        Node::Name(name) => Value::Number(*names.get(name).ok_or_else(|| {
            let mut known: Vec<&str> = names.keys().map(String::as_str).collect();
            known.sort_unstable();
            anyhow::anyhow!(
                "'{name}' is not a value this expression can read (it has: {})",
                if known.is_empty() { "nothing".to_owned() } else { known.join(", ") }
            )
        })?),
        Node::Neg(inner) => Value::Number(-number(inner)?),
        Node::Binary(op, a, b) => {
            let (a, b) = (number(a)?, number(b)?);
            Value::Number(match op {
                '+' => a + b,
                '-' => a - b,
                '*' => a * b,
                '/' => {
                    if b == 0.0 {
                        bail!("the expression divides by zero");
                    }
                    a / b
                }
                _ => {
                    if b == 0.0 {
                        bail!("the expression takes a remainder by zero");
                    }
                    a.rem_euclid(b.abs()) * if b < 0.0 { -1.0 } else { 1.0 }
                }
            })
        }
        Node::FloorDiv(a, b) => {
            let (a, b) = (number(a)?, number(b)?);
            if b == 0.0 {
                bail!("the expression divides by zero");
            }
            Value::Number((a / b).floor())
        }
        Node::Power(a, b) => {
            let (a, b) = (number(a)?, number(b)?);
            if b.abs() > 64.0 {
                bail!("the exponent {b} is larger than this format allows (64)");
            }
            Value::Number(a.powf(b))
        }
        Node::Test(op, a, b) => {
            let (a, b) = (number(a)?, number(b)?);
            Value::Number(f64::from(match op.as_str() {
                "<" => a < b,
                "<=" => a <= b,
                ">" => a > b,
                ">=" => a >= b,
                "and" => a != 0.0 && b != 0.0,
                _ => a != 0.0 || b != 0.0,
            }))
        }
        Node::Call(name, args) => {
            let args: Vec<Value> =
                args.iter().map(|a| value_of(a, names, helpers)).collect::<Result<_>>()?;
            Value::Number(match scalar_helper(name, &args) {
                Some(result) => result?,
                None => helpers.call(name, &args)?,
            })
        }
    })
}

/// The selections a scalar expression reads, so they can be requested before the run. The
/// first argument of such a helper has to be a literal: the runner must know which columns
/// to ask the integrator for before it integrates.
pub fn selections(node: &Node, into: &mut Vec<String>) -> Result<()> {
    const READS_A_SELECTION: [&str; 9] = [
        "value",
        "maximum",
        "minimum",
        "t_of_max",
        "final",
        "initial",
        "auc",
        "loglinear_slope",
        "loglinear_intercept",
    ];
    match node {
        Node::Call(name, args) => {
            if READS_A_SELECTION.contains(&name.as_str()) {
                match args.first() {
                    Some(Node::Text(selection)) => {
                        if !into.contains(selection) {
                            into.push(selection.clone());
                        }
                    }
                    _ => bail!(
                        "the selection '{name}' reads must be written out in the manifest — the \
                         runner has to know which columns to read before it integrates"
                    ),
                }
            }
            for arg in args {
                selections(arg, into)?;
            }
        }
        Node::Neg(a) => selections(a, into)?,
        Node::Binary(_, a, b) | Node::Test(_, a, b) | Node::FloorDiv(a, b) | Node::Power(a, b) => {
            selections(a, into)?;
            selections(b, into)?;
        }
        _ => {}
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    struct None_;
    impl Helpers for None_ {
        fn call(&self, name: &str, _args: &[Value]) -> Result<f64> {
            bail!("no helper '{name}' here")
        }
    }

    fn eval_str(src: &str) -> Result<f64> {
        let names = HashMap::from([("body_weight".to_owned(), 80.0)]);
        eval(&parse(src)?, &names, &None_)
    }

    #[test]
    fn arithmetic_matches_python() {
        assert_eq!(eval_str("0.5 * body_weight").unwrap(), 40.0);
        assert_eq!(eval_str("1.25 + 0.1304487179487182 * 0").unwrap(), 1.25);
        assert_eq!(eval_str("-2 ** 2").unwrap(), -4.0, "** binds tighter than unary minus");
        assert_eq!(eval_str("7 // 2 + 7 % 2").unwrap(), 4.0);
        assert_eq!(eval_str("(1 + 2) * 3").unwrap(), 9.0);
    }

    #[test]
    fn a_comparison_is_one_or_zero() {
        assert_eq!(eval_str("7.8 <= body_weight / 10 and body_weight / 10 < 11.1").unwrap(), 1.0);
        assert_eq!(eval_str("body_weight > 80 or body_weight >= 80 and 1 > 2").unwrap(), 0.0);
        assert!(eval_str("1 < 2 < 3").is_err(), "a chained comparison is refused");
    }

    #[test]
    fn only_the_declared_names_and_helpers_are_reachable() {
        for bad in ["__import__('os')", "body_weight.__class__", "open('f')", "[1][0]", "a if b else c"] {
            assert!(eval_str(bad).is_err(), "{bad} should not evaluate");
        }
    }

    #[test]
    fn a_logarithm_of_zero_is_an_error_not_minus_infinity() {
        let err = eval_str("log(0)").unwrap_err().to_string();
        assert!(err.contains("undefined"), "{err}");
    }

    #[test]
    fn the_selections_an_expression_reads_are_found() {
        let node = parse("100 * value('[Cve_icg]', 15) / maximum('[Cve_icg]') + final('Afeces')").unwrap();
        let mut found = Vec::new();
        selections(&node, &mut found).unwrap();
        assert_eq!(found, ["[Cve_icg]", "Afeces"]);
    }

    #[test]
    fn a_computed_selection_is_refused() {
        let node = parse("value('a' , 1) + maximum(2 * 3)").unwrap();
        let err = selections(&node, &mut Vec::new()).unwrap_err().to_string();
        assert!(err.contains("written out in the manifest"), "{err}");
    }
}
