//! MathML, in the subset SBML uses: parsed into a named tree, then linked against a
//! model's symbol table into an expression that evaluates over a flat value vector.
//!
//! Linking is separate from parsing because the symbols a document defines are only known
//! once the whole document is read, and because the names an expression reads are what
//! orders the initial assignments and the assignment rules.

use std::collections::BTreeSet;

use anyhow::{bail, Result};
use roxmltree::Node;

/// An operator with a fixed arity, or one that folds over its arguments.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Op {
    Plus,
    Minus,
    Times,
    Divide,
    Power,
    Root,
    Abs,
    Exp,
    Ln,
    Log,
    Floor,
    Ceiling,
    Min,
    Max,
    Eq,
    Neq,
    Lt,
    Gt,
    Leq,
    Geq,
    And,
    Or,
    Xor,
    Not,
    Piecewise,
    Sin,
    Cos,
    Tan,
    Asin,
    Acos,
    Atan,
    Sinh,
    Cosh,
    Tanh,
}

/// A MathML tree with names still in it.
#[derive(Clone, Debug)]
pub enum Ast {
    Number(f64),
    /// `<ci>` — a species, compartment, parameter or reaction id.
    Name(String),
    /// `<csymbol>` time.
    Time,
    /// `<csymbol>` avogadro.
    Avogadro,
    True,
    False,
    Apply(Op, Vec<Ast>),
}

impl Ast {
    /// Every name this tree reads, which is what the initialisation order is built from.
    pub fn names(&self, into: &mut BTreeSet<String>) {
        match self {
            Ast::Name(n) => {
                into.insert(n.clone());
            }
            Ast::Apply(_, args) => args.iter().for_each(|a| a.names(into)),
            _ => {}
        }
    }
}

fn op_of(tag: &str) -> Option<Op> {
    Some(match tag {
        "plus" => Op::Plus,
        "minus" => Op::Minus,
        "times" => Op::Times,
        "divide" => Op::Divide,
        "power" => Op::Power,
        "root" => Op::Root,
        "abs" => Op::Abs,
        "exp" => Op::Exp,
        "ln" => Op::Ln,
        "log" => Op::Log,
        "floor" => Op::Floor,
        "ceiling" => Op::Ceiling,
        "min" => Op::Min,
        "max" => Op::Max,
        "eq" => Op::Eq,
        "neq" => Op::Neq,
        "lt" => Op::Lt,
        "gt" => Op::Gt,
        "leq" => Op::Leq,
        "geq" => Op::Geq,
        "and" => Op::And,
        "or" => Op::Or,
        "xor" => Op::Xor,
        "not" => Op::Not,
        "sin" => Op::Sin,
        "cos" => Op::Cos,
        "tan" => Op::Tan,
        "arcsin" => Op::Asin,
        "arccos" => Op::Acos,
        "arctan" => Op::Atan,
        "sinh" => Op::Sinh,
        "cosh" => Op::Cosh,
        "tanh" => Op::Tanh,
        _ => return None,
    })
}

/// Elements that carry no mathematics and are skipped wherever they appear.
fn is_noise(tag: &str) -> bool {
    matches!(tag, "annotation" | "annotation-xml" | "semantics" | "notes")
}

fn children<'a, 'i>(node: Node<'a, 'i>) -> impl Iterator<Item = Node<'a, 'i>> {
    node.children().filter(|c| c.is_element() && !is_noise(c.tag_name().name()))
}

/// Parse the single expression inside a `<math>` element.
pub fn parse_math(math: Node) -> Result<Ast> {
    let mut it = children(math);
    let Some(first) = it.next() else { bail!("<math> element is empty") };
    // `<semantics>` wraps the real expression together with annotations.
    let first = if first.tag_name().name() == "semantics" {
        children(first).next().unwrap_or(first)
    } else {
        first
    };
    parse_node(first)
}

fn text_of(node: Node) -> String {
    node.text().unwrap_or_default().trim().to_owned()
}

fn parse_node(node: Node) -> Result<Ast> {
    let tag = node.tag_name().name();
    match tag {
        "cn" => {
            let kind = node.attribute("type").unwrap_or("real");
            let body = text_of(node);
            match kind {
                "integer" | "real" => Ok(Ast::Number(parse_number(&body)?)),
                "e-notation" => {
                    // <cn type="e-notation"> 2 <sep/> 3 </cn> is 2e3.
                    let parts: Vec<String> =
                        node.children().filter(|c| c.is_text()).map(|c| text_of(c)).collect();
                    let mantissa = parse_number(parts.first().map(String::as_str).unwrap_or("0"))?;
                    let exponent = parse_number(parts.get(1).map(String::as_str).unwrap_or("0"))?;
                    Ok(Ast::Number(mantissa * 10f64.powf(exponent)))
                }
                "rational" => {
                    let parts: Vec<String> =
                        node.children().filter(|c| c.is_text()).map(|c| text_of(c)).collect();
                    let num = parse_number(parts.first().map(String::as_str).unwrap_or("0"))?;
                    let den = parse_number(parts.get(1).map(String::as_str).unwrap_or("1"))?;
                    Ok(Ast::Number(num / den))
                }
                other => bail!("<cn type=\"{other}\"> is not supported"),
            }
        }
        "ci" => Ok(Ast::Name(text_of(node))),
        "csymbol" => {
            let url = node.attribute("definitionURL").unwrap_or_default();
            if url.ends_with("/time") {
                Ok(Ast::Time)
            } else if url.ends_with("/avogadro") {
                Ok(Ast::Avogadro)
            } else if url.ends_with("/delay") {
                bail!("delay() is not supported")
            } else {
                bail!("csymbol '{url}' is not supported")
            }
        }
        "true" => Ok(Ast::True),
        "false" => Ok(Ast::False),
        "exponentiale" => Ok(Ast::Number(std::f64::consts::E)),
        "pi" => Ok(Ast::Number(std::f64::consts::PI)),
        "infinity" => Ok(Ast::Number(f64::INFINITY)),
        "notanumber" => Ok(Ast::Number(f64::NAN)),
        "apply" => {
            let mut it = children(node);
            let Some(head) = it.next() else { bail!("<apply> is empty") };
            let head_tag = head.tag_name().name();
            if head_tag == "piecewise" {
                return parse_piecewise(head);
            }
            let Some(op) = op_of(head_tag) else {
                bail!("operator <{head_tag}> is not supported (a functionDefinition call, perhaps)")
            };
            let args = it.map(parse_node).collect::<Result<Vec<_>>>()?;
            // <log/> with a <logbase> child: the base comes first, as for <root/>.
            Ok(Ast::Apply(op, args))
        }
        "piecewise" => parse_piecewise(node),
        "logbase" | "degree" => {
            let Some(inner) = children(node).next() else { bail!("<{tag}> is empty") };
            parse_node(inner)
        }
        other => bail!("<{other}> is not supported in MathML"),
    }
}

/// `<piecewise>` becomes `Apply(Piecewise, [value, condition, value, condition, …, otherwise?])`,
/// which keeps the evaluator a flat loop.
fn parse_piecewise(node: Node) -> Result<Ast> {
    let mut args = Vec::new();
    for piece in children(node) {
        match piece.tag_name().name() {
            "piece" => {
                let mut parts = children(piece);
                let (Some(value), Some(cond)) = (parts.next(), parts.next()) else {
                    bail!("<piece> needs a value and a condition")
                };
                args.push(parse_node(value)?);
                args.push(parse_node(cond)?);
            }
            "otherwise" => {
                let Some(value) = children(piece).next() else { bail!("<otherwise> is empty") };
                args.push(parse_node(value)?);
            }
            other => bail!("<{other}> is not allowed inside <piecewise>"),
        }
    }
    Ok(Ast::Apply(Op::Piecewise, args))
}

fn parse_number(text: &str) -> Result<f64> {
    text.trim()
        .parse::<f64>()
        .map_err(|_| anyhow::anyhow!("'{text}' is not a number"))
}

/// An expression over a model's flat value vector.
#[derive(Clone, Debug)]
pub enum Expr {
    Const(f64),
    /// The value held in this slot: a parameter, a compartment size, or a species amount.
    Slot(usize),
    /// A species referenced in concentration: its amount divided by its compartment's size.
    Conc { species: usize, compartment: usize },
    Time,
    Apply(Op, Vec<Expr>),
}

impl Expr {
    pub fn eval(&self, vals: &[f64], time: f64) -> f64 {
        match self {
            Expr::Const(v) => *v,
            Expr::Slot(i) => vals[*i],
            Expr::Conc { species, compartment } => vals[*species] / vals[*compartment],
            Expr::Time => time,
            Expr::Apply(op, args) => apply(*op, args, vals, time),
        }
    }

    /// Is this expression a plain number? Used to keep the initialisation order small.
    pub fn as_const(&self) -> Option<f64> {
        match self {
            Expr::Const(v) => Some(*v),
            _ => None,
        }
    }
}

/// Comparisons, logic, `min`/`max` and `piecewise` are deliberately NaN-strict: a NaN in
/// means a NaN out. Rust's own `max` ignores a NaN and a comparison with one is simply false,
/// which would make this engine's control flow opaque to the solver's sparsity probe — the
/// probe pushes a NaN through one state variable and sees which derivatives become NaN. A
/// piecewise that swallowed it would hide a dependency, and a Jacobian missing an entry
/// quietly stalls the Newton iteration instead of failing.
fn nan_strict(values: impl IntoIterator<Item = f64>) -> Option<f64> {
    values.into_iter().any(f64::is_nan).then_some(f64::NAN)
}

fn apply(op: Op, args: &[Expr], vals: &[f64], t: f64) -> f64 {
    let a = |i: usize| args[i].eval(vals, t);
    let truth = |v: f64| v != 0.0;
    match op {
        Op::Plus => args.iter().map(|e| e.eval(vals, t)).sum(),
        Op::Times => args.iter().map(|e| e.eval(vals, t)).product(),
        Op::Minus => {
            if args.len() == 1 {
                -a(0)
            } else {
                a(0) - a(1)
            }
        }
        Op::Divide => a(0) / a(1),
        Op::Power => a(0).powf(a(1)),
        // <root/> carries its degree first when one is given, 2 otherwise.
        Op::Root => {
            if args.len() == 1 {
                a(0).sqrt()
            } else {
                a(1).powf(1.0 / a(0))
            }
        }
        Op::Abs => a(0).abs(),
        Op::Exp => a(0).exp(),
        Op::Ln => a(0).ln(),
        Op::Log => {
            if args.len() == 1 {
                a(0).log10()
            } else {
                a(1).log(a(0))
            }
        }
        Op::Floor => a(0).floor(),
        Op::Ceiling => a(0).ceil(),
        Op::Min => {
            let values: Vec<f64> = args.iter().map(|e| e.eval(vals, t)).collect();
            nan_strict(values.iter().copied())
                .unwrap_or_else(|| values.into_iter().fold(f64::INFINITY, f64::min))
        }
        Op::Max => {
            let values: Vec<f64> = args.iter().map(|e| e.eval(vals, t)).collect();
            nan_strict(values.iter().copied())
                .unwrap_or_else(|| values.into_iter().fold(f64::NEG_INFINITY, f64::max))
        }
        Op::Eq => compare(a(0), a(1), |x, y| x == y),
        Op::Neq => compare(a(0), a(1), |x, y| x != y),
        Op::Lt => compare(a(0), a(1), |x, y| x < y),
        Op::Gt => compare(a(0), a(1), |x, y| x > y),
        Op::Leq => compare(a(0), a(1), |x, y| x <= y),
        Op::Geq => compare(a(0), a(1), |x, y| x >= y),
        Op::And => {
            let values: Vec<f64> = args.iter().map(|e| e.eval(vals, t)).collect();
            nan_strict(values.iter().copied())
                .unwrap_or_else(|| bool_to_f64(values.into_iter().all(truth)))
        }
        Op::Or => {
            let values: Vec<f64> = args.iter().map(|e| e.eval(vals, t)).collect();
            nan_strict(values.iter().copied())
                .unwrap_or_else(|| bool_to_f64(values.into_iter().any(truth)))
        }
        Op::Xor => {
            let values: Vec<f64> = args.iter().map(|e| e.eval(vals, t)).collect();
            nan_strict(values.iter().copied()).unwrap_or_else(|| {
                bool_to_f64(values.into_iter().filter(|v| truth(*v)).count() % 2 == 1)
            })
        }
        Op::Not => {
            let v = a(0);
            nan_strict([v]).unwrap_or_else(|| bool_to_f64(!truth(v)))
        }
        Op::Piecewise => {
            let mut i = 0;
            while i + 1 < args.len() {
                let condition = args[i + 1].eval(vals, t);
                if condition.is_nan() {
                    return f64::NAN;
                }
                if truth(condition) {
                    return args[i].eval(vals, t);
                }
                i += 2;
            }
            // The trailing <otherwise>, or NaN when every condition was false and none was given.
            if args.len() % 2 == 1 {
                args[args.len() - 1].eval(vals, t)
            } else {
                f64::NAN
            }
        }
        Op::Sin => a(0).sin(),
        Op::Cos => a(0).cos(),
        Op::Tan => a(0).tan(),
        Op::Asin => a(0).asin(),
        Op::Acos => a(0).acos(),
        Op::Atan => a(0).atan(),
        Op::Sinh => a(0).sinh(),
        Op::Cosh => a(0).cosh(),
        Op::Tanh => a(0).tanh(),
    }
}

fn compare(x: f64, y: f64, by: impl Fn(f64, f64) -> bool) -> f64 {
    nan_strict([x, y]).unwrap_or_else(|| bool_to_f64(by(x, y)))
}

fn bool_to_f64(b: bool) -> f64 {
    if b {
        1.0
    } else {
        0.0
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ast(xml: &str) -> Ast {
        let doc = roxmltree::Document::parse(xml).unwrap();
        parse_math(doc.root_element()).unwrap()
    }

    fn eval(a: &Ast) -> f64 {
        link(a).eval(&[], 0.0)
    }

    /// Link with no symbols at all: the tests below use numbers only.
    fn link(a: &Ast) -> Expr {
        match a {
            Ast::Number(v) => Expr::Const(*v),
            Ast::Apply(op, args) => Expr::Apply(*op, args.iter().map(link).collect()),
            Ast::True => Expr::Const(1.0),
            Ast::False => Expr::Const(0.0),
            other => panic!("not a number: {other:?}"),
        }
    }

    #[test]
    fn arithmetic_follows_mathml() {
        let a = ast(
            r#"<math xmlns="http://www.w3.org/1998/Math/MathML"><apply><minus/>
                <cn>7</cn><apply><times/><cn>2</cn><cn>3</cn></apply></apply></math>"#,
        );
        assert_eq!(eval(&a), 1.0);
    }

    #[test]
    fn piecewise_takes_the_first_true_piece() {
        let a = ast(
            r#"<math xmlns="http://www.w3.org/1998/Math/MathML"><piecewise>
                <piece><cn>1</cn><apply><lt/><cn>3</cn><cn>2</cn></apply></piece>
                <piece><cn>2</cn><apply><geq/><cn>3</cn><cn>3</cn></apply></piece>
                <otherwise><cn>9</cn></otherwise></piecewise></math>"#,
        );
        assert_eq!(eval(&a), 2.0);
    }

    #[test]
    fn a_unary_minus_negates() {
        let a = ast(
            r#"<math xmlns="http://www.w3.org/1998/Math/MathML">
                <apply><minus/><cn>4</cn></apply></math>"#,
        );
        assert_eq!(eval(&a), -4.0);
    }

    #[test]
    fn names_are_collected_for_the_dependency_order() {
        let a = ast(
            r#"<math xmlns="http://www.w3.org/1998/Math/MathML"><apply><divide/>
                <ci> Qh </ci><ci> Qlu </ci></apply></math>"#,
        );
        let mut names = BTreeSet::new();
        a.names(&mut names);
        assert_eq!(names.into_iter().collect::<Vec<_>>(), ["Qh", "Qlu"]);
    }
}
