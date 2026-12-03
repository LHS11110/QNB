// node tests/js/catgeneral.test.cjs — 2D editing of general categories.
const assert = require("node:assert/strict");
global.window = {};
require("../../qnb/static/catedit.js");
const CE = window.QNBCatEdit;

const apply = (text, action) => {
  const res = CE.mutate(text, action);
  assert.ok(!res.error, `${action.type}: ${res.error}`);
  return res.text;
};

// ---------------------------------------------------------------- general categories
const CAT = [
  "category C, D",
  "object A, B, X : C",
  "morphism f : A -> B",
  "morphism g : B -> X",
  "functor F : C -> D",
  "functor G : C -> D",
  "nat alpha : F => G",
  "",
  "theorem naturality_comp : G(g ∘ f) ∘ alpha(A) = alpha(X) ∘ F(g) ∘ F(f) by",
  "  functor_comp",
  "  rfl",
  "",
].join("\n");

let p = CE.parseSource(CAT);
const C = p.frames.find((f) => f.name === "C");
assert.equal(C.kind, "category");
assert.deepEqual(C.entities, ["A", "B", "X"]);
assert.deepEqual(C.fks.map((f) => [f.name, f.src, f.dst]), [["f", "A", "B"], ["g", "B", "X"]]);
assert.deepEqual(p.functors.map((f) => [f.name, f.source, f.target]), [["F", "C", "D"], ["G", "C", "D"]]);
assert.ok(p.frames.some((f) => f.name === "D" && f.kind === "category"));
assert.equal(p.schemas.length, 0, "database schemas stay separate");

// add an object and a morphism: written right after the category's declarations
let t = apply(CAT, { type: "addEntity", schema: "C", name: "Y" });
assert.match(t, /morphism g : B -> X\nobject Y : C\n/);
t = apply(t, { type: "addFk", schema: "C", src: "X", dst: "Y", name: "h" });
assert.match(t, /object Y : C\nmorphism h : X -> Y\n/);
p = CE.parseSource(t);
assert.deepEqual(p.frames.find((f) => f.name === "C").fks.map((f) => f.name), ["f", "g", "h"]);

// axiom from a commuting path
t = apply(t, { type: "addEquation", schema: "C", name: "tri", lhsText: "h ∘ g", rhsText: "h ∘ g" });
assert.match(t, /axiom tri : h ∘ g = h ∘ g/);
assert.equal(CE.parseSource(t).frames.find((f) => f.name === "C").equations[0].name, "tri");

// rename an object everywhere it is used, including inside the theorem
t = apply(t, { type: "renameEntity", schema: "C", entity: "A", newName: "Src" });
assert.match(t, /object Src, B, X : C/);
assert.match(t, /alpha\(Src\)/);
assert.match(t, /morphism f : Src -> B/);

// rename a morphism
t = apply(t, { type: "updateFk", schema: "C", name: "g", newName: "gg" });
assert.match(t, /morphism gg : B -> X/);
assert.match(t, /G\(gg ∘ f\)/);

// retarget a morphism that shares a line: split it out
const shared = apply("category K\nobject P, Q, R : K\nmorphism u, v : P -> Q\n", { type: "updateFk", schema: "K", name: "v", dst: "R" });
assert.match(shared, /morphism u : P -> Q\nmorphism v : P -> R/);

// deleting an object drops its morphisms and the axioms that use them
t = apply(t, { type: "deleteEntity", schema: "C", entity: "Y" });
assert.doesNotMatch(t, /object Y/);
assert.doesNotMatch(t, /morphism h/);
assert.doesNotMatch(t, /axiom tri/);

// functors between categories, and deleting one removes the natural transformations on it
t = apply(t, { type: "addMapping", source: "C", target: "D", name: "H" });
assert.match(t, /functor H : C -> D/);
t = apply(t, { type: "deleteMapping", name: "G" });
assert.doesNotMatch(t, /functor G/);
assert.doesNotMatch(t, /nat alpha/);

// new category from the toolbar
t = apply("", { type: "addSchema", kind: "category", name: "Set0" });
assert.match(t, /^category Set0\nobject A, B : Set0\nmorphism f : A -> B/);

// scene: categories draw as frames with object nodes and morphism arrows, no attribute buttons
let scene = CE.buildScene(CE.parseSource(CAT));
assert.ok(scene.entityNodes.get("C.A"));
assert.equal(scene.entityNodes.get("C.A").addAttrBtn, null);
assert.ok(scene.fkArrows.some((a) => a.fk.name === "f"));
assert.ok(scene.mappingBadges.some((b) => b.mapping.name === "F" && b.mapping.functor));

// mixing: a database schema next to categories keeps them apart
const MIX = ["schema S", "  entity E", "", CAT].join("\n");
p = CE.parseSource(MIX);
assert.deepEqual(p.frames.map((f) => [f.name, f.kind]), [["S", "schema"], ["C", "category"], ["D", "category"]]);
t = apply(MIX, { type: "addEntity", schema: "S", name: "E2" });
assert.match(t, /entity E, E2/);

// orchestration blocks are no longer part of the category language
assert.ok(!CE.parseSource("orchestration X\n  input a : text\n").frames.length);

process.stdout.write(t.length ? "" : "");
console.log("catgeneral: all checks passed");
