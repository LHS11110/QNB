// node tests/js/rustfn.test.cjs — Rust function discovery and random argument generation for function-level debugging.
const assert = require("node:assert/strict");
global.window = {};
const R = require("../../qnb/static/rustfn.js");

const SRC = `use std::collections::HashMap;
// fn commented(x: i32) {}
struct Stack<T> {
    items: Vec<T>,
}

impl<T: Clone> Stack<T> {
    fn new() -> Self {
        Stack { items: Vec::new() }
    }
    pub fn push_all(&mut self, xs: &[T]) -> usize {
        let s = "fn fake() { }";
        for x in xs {
            self.items.push(x.clone());
        }
        self.items.len()
    }
    fn peek(&self) -> Option<&T> { self.items.last() }
}

trait Shape {
    fn area(&self) -> f64;
    fn twice(&self) -> f64 { self.area() * 2.0 }
}

impl Shape for Circle where Circle: Clone {
    fn area(&self) -> f64 { 3.0 * self.r * self.r }
}

#[derive(Clone)]
struct Circle { r: f64 }

impl Circle {
    fn with_radius(r: f64) -> Circle { Circle { r } }
}

pub fn count_words<'a>(text: &'a str, stop: &[&str], limit: usize) -> HashMap<&'a str, usize> {
    fn helper(x: i32) -> i32 { x }
    let mut m = HashMap::new();
    m
}

fn apply<F: Fn(i32) -> i32>(f: F, mut v: Vec<i32>, pair: (u8, bool), grid: [[i32; 2]; 2]) -> Vec<i32> {
    v.iter().map(|x| f(*x)).collect()
}

#[cfg(test)]
mod tests {
    fn hidden() {}
}

fn main() {
    let c = '}';
    println!("{}", c);
}
`;

const fns = R.parse(SRC);
const byName = Object.fromEntries(fns.map((f) => [f.name, f]));
assert.deepEqual(fns.map((f) => f.name), ["new", "push_all", "peek", "area", "with_radius", "count_words", "apply", "main"]);
assert.equal(byName.new.implType, "Stack");
assert.equal(byName.new.line, 8);
assert.equal(byName.push_all.selfKind, "&mut self");
assert.deepEqual(byName.push_all.params, [{ name: "xs", type: "&[T]" }]);
assert.equal(byName.peek.selfKind, "&self");
assert.equal(byName.area.implType, "Circle", "impl Trait for Type with a where clause");
assert.equal(byName.with_radius.ret, "Circle");
assert.deepEqual(byName.count_words.params.map((p) => p.type), ["&'a str", "&[&str]", "usize"]);
assert.equal(byName.count_words.line, 37);
assert.deepEqual(byName.apply.params.map((p) => p.name), ["f", "v", "pair", "grid"]);
assert.deepEqual(byName.apply.generics, ["F"]);
assert.deepEqual(byName.push_all.generics, ["T"]);
assert.equal(byName.apply.ret, "Vec<i32>");
assert.ok(byName.main.isMain);
assert.equal(byName.main.line, 52);
assert.ok(!fns.some((f) => ["helper", "hidden", "twice", "commented", "fake"].includes(f.name)));
assert.equal(R.signature(byName.push_all), "Stack::push_all(&mut self, xs: &[T]) -> usize");

// random values are valid-looking Rust expressions of the right shape
const random = R.rng(7);
const ctx = { functions: fns, random };
const value = (type, extra = {}) => R.randomValue(type, { ...ctx, ...extra });
assert.match(value("i32"), /^-?\d+$/);
assert.match(value("usize"), /^\d+$/);
assert.match(value("f64"), /^-?\d+\.\d$/);
assert.match(value("bool"), /^(true|false)$/);
assert.match(value("char"), /^'[a-z]'$/);
assert.match(value("String"), /^String::from\("[a-z]+"\)$/);
assert.match(value("&str"), /^"[a-z]+"$/);
assert.match(value("&'a str"), /^"[a-z]+"$/);
assert.match(value("Vec<i32>"), /^vec!\[-?\d+(, -?\d+){2,5}\]$/);
assert.match(value("&[u8]"), /^&\[\d+(, \d+)+\]$/);
assert.match(value("&mut Vec<String>"), /^&mut vec!\[String::from/);
assert.match(value("[i32; 4]"), /^\[-?\d+, -?\d+, -?\d+, -?\d+\]$/);
assert.match(value("(u8, bool)"), /^\(\d+, (true|false)\)$/);
assert.match(value("HashMap<String, usize>"), /^std::collections::HashMap::from\(\[\(String::from\("[a-z]+"\), \d+\)/);
assert.match(value("std::collections::HashSet<char>"), /^std::collections::HashSet::from\(\['[a-z]'/);
assert.match(value("Option<Box<i32>>"), /^(Some\(Box::new\(-?\d+\)\)|None)$/);
assert.match(value("Rc<RefCell<Vec<i32>>>"), /^std::rc::Rc::new\(std::cell::RefCell::new\(vec!\[/);
assert.match(value("T", { generics: ["T"] }), /^-?\d+$/);
assert.match(value("Circle"), /^Circle::with_radius\(-?\d+\.\d\)$/);
assert.equal(value("Unknown"), "Default::default()");

const start = R.defaults(byName.push_all, fns, R.rng(3));
assert.equal(start.self, "Stack::new()");
assert.equal(start.args.length, 1);
assert.match(start.args[0], /^&\[-?\d+/);
assert.equal(R.defaults(byName.count_words, fns, R.rng(3)).self, null);

// the same seed gives the same values; edits that keep the signature keep the key
assert.equal(R.randomValue("Vec<u32>", { random: R.rng(42) }), R.randomValue("Vec<u32>", { random: R.rng(42) }));
assert.equal(R.key(R.parse("fn f(a: i32) {}\n")[0]), R.key(R.parse("\n\nfn f(a: i32) { a + 1; }\n")[0]));
console.log("rustfn tests passed");
